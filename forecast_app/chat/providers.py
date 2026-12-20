"""Model providers and the fallback order.

    Bedrock (Nova Micro / Titan)           when config.use_bedrock()
      -> external OpenAI-compatible API    when config.api() is set (Groq, xAI, ...)
      -> on-host models (local_models.py)  Qwen chat if installed, bge-small embeddings
      -> guided reply                      SmolLM2 intent pick + template

Each provider returns plain data; validation lives in guards.py and assistant.py.
"""
import json
import logging
import re
import subprocess
import threading
import time

from botocore.exceptions import BotoCoreError, ClientError

from .. import aws, config
from .. import telemetry as obs


# Bedrock ---------------------------------------------------------------------------------------

def bedrock():
    return aws.client("bedrock-runtime")


def titan_embed(text):
    import math
    model = config.embed_model()
    data = bedrock().invoke_model(modelId=model, contentType="application/json",
                                  body=json.dumps({"inputText": text, "normalize": True}))
    result = json.loads(data["body"].read())
    obs.usage("embedding", result.get("inputTextTokenCount"), model)
    vector = result["embedding"]
    if not vector or not all(math.isfinite(x) for x in vector):
        raise ValueError
    return vector


def converse(system, text, max_tokens):
    model = config.chat_model()
    response = bedrock().converse(modelId=model, system=[{"text": system}],
                                  messages=[{"role": "user", "content": [{"text": text}]}],
                                  inferenceConfig={"maxTokens": max_tokens, "temperature": 0.0})
    for key in ("input", "output"):
        obs.usage(key, response.get("usage", {}).get(key + "Tokens"), model)
    obs.bind(bedrock_request=response.get("ResponseMetadata", {}).get("RequestId"))
    return response["output"]["message"]["content"][0]["text"]


# Transient errors are retried on the next request; anything else (no quota, no model access, no
# credentials) means Bedrock is unavailable, so it is skipped for BEDROCK_RETRY_SECONDS.
TRANSIENT = {"ThrottlingException", "ServiceUnavailableException", "ModelNotReadyException",
             "InternalServerException", "ModelTimeoutException", "ReadTimeoutError", "ConnectTimeoutError"}
_unavailable = {}       # primary name -> time Bedrock refused it


def bedrock_available(name):
    since = _unavailable.get(name)
    return since is None or time.monotonic() - since >= config.bedrock_retry_seconds()


def primary_or_local(primary, fallback, model, name=None):
    """Bedrock first (if enabled and available). On an SDK error, or with Bedrock off, use the fallback.

    With name=None the fallback returns (value, model_label)."""
    if config.use_bedrock() and (bedrock_available(primary.__name__) or not config.local_fallback()):
        try:
            with obs.stage("bedrock." + primary.__name__, model=model):
                value = primary()
            _unavailable.pop(primary.__name__, None)
            return value, "Bedrock"
        except (ClientError, BotoCoreError) as exc:
            obs.bind(incomplete=True)
            if not config.local_fallback():
                raise
            code = exc.response["Error"]["Code"] if isinstance(exc, ClientError) else type(exc).__name__
            if code not in TRANSIENT:
                _unavailable[primary.__name__] = time.monotonic()
            logging.warning("Bedrock %s unavailable (%s), using %s", primary.__name__, code, name or "fallback")
    elif not config.local_fallback():
        raise ValueError("No model provider: set USE_BEDROCK=1 or LOCAL_FALLBACK=1")
    with obs.stage("fallback." + primary.__name__, model=name or "local") as span:
        value = fallback()
        if name is None:
            value, name = value
            span.update(model=name)
        return value, name


# External OpenAI-compatible API ----------------------------------------------------------------

API_NAMES = {"api.x.ai": "xAI API", "api.groq.com": "Groq API"}


def api_configured():
    return config.api() is not None


def api_label():
    settings = config.api()
    host = re.sub(r"^https?://([^/]+).*$", r"\1", settings["base"])
    return settings["model"] + f" ({API_NAMES.get(host, host)})"


def reply_schema(citations):
    cites = ({"type": "array", "items": {"type": "string", "enum": citations}} if citations
             else {"type": "array", "maxItems": 0, "items": {"type": "string"}})
    return {"type": "object", "required": ["answer", "citations"], "additionalProperties": False,
            "properties": {"answer": {"type": "string"}, "citations": cites}}


def parse_json(text):
    """Accept a bare JSON object or one wrapped in a Markdown code fence."""
    text = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    return json.loads(fenced.group(1) if fenced else text)


def api_chat(system, user, schema, max_tokens=None):
    """One schema-constrained chat completion.

    Strict json_schema first; on HTTP 400 retry once in json_object mode with the schema in the
    prompt. HTTP 429 honours Retry-After (at most twice, 10 s each). The key is sent only in the
    Authorization header and never logged or traced."""
    import requests
    settings = config.api()
    model = settings["model"]
    strict = {"type": "json_schema", "json_schema": {"name": "reply", "strict": True, "schema": schema}}
    loose = {"type": "json_object"}
    with obs.stage("api.chat", model=model) as span:
        try:
            formats, attempt, waits = [strict, loose], 0, 0
            while attempt < len(formats):
                fmt = formats[attempt]
                prompt = system if fmt is strict else (
                    system + "\nReturn only a JSON object matching this JSON schema: " + json.dumps(schema))
                body = dict(model=model, temperature=0, response_format=fmt,
                            max_completion_tokens=max_tokens or settings["max_tokens"],
                            messages=[{"role": "system", "content": prompt}, {"role": "user", "content": user}])
                if settings["reasoning_effort"]:
                    body["reasoning_effort"] = settings["reasoning_effort"]
                response = requests.post(settings["base"] + "/chat/completions", json=body,
                                         timeout=settings["timeout"],
                                         headers={"Authorization": "Bearer " + settings["key"]})
                span.update(http=response.status_code, mode="strict" if fmt is strict else "json_object")
                if response.status_code == 429 and waits < 2:
                    try:
                        delay = min(float(response.headers.get("retry-after", 2)), 10.0)
                    except ValueError:
                        delay = 2.0
                    waits += 1
                    span.update(rate_limited=waits)
                    time.sleep(delay)
                    continue
                if response.status_code == 400 and attempt == 0:
                    logging.warning("API rejected strict schema (400), retrying in JSON mode")
                    attempt += 1
                    continue
                if response.status_code >= 400:
                    raise ValueError(f"HTTP {response.status_code}")
                break
            data = response.json()
            usage = data.get("usage") or {}
            obs.usage("input", usage.get("prompt_tokens"), model, "api")
            obs.usage("output", usage.get("completion_tokens"), model, "api")
            return parse_json(data["choices"][0]["message"]["content"] or ""), api_label()
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
            reason = str(exc) if str(exc).startswith("HTTP ") else type(exc).__name__
            span.update(outcome="error", error=reason)
            obs.bind(incomplete=True)
            raise ValueError("External API unavailable (" + reason + ")") from None


# On-host models --------------------------------------------------------------------------------

_local_lock = threading.Lock()


def local_llm():
    """True when the open-source chat model file is installed."""
    return (config.model_root() / config.local_chat_file()).exists()


def local(**request):
    """Run one request in the isolated model runtime (its own venv; no AWS environment inherited)."""
    root = config.model_root()
    with _local_lock:   # one inference at a time on a small host
        try:
            proc = subprocess.run(
                [str(root / "runtime" / "bin" / "python"), str(config.LOCAL_MODELS_SCRIPT)],
                env={"MODEL_ROOT": str(root), "LOCAL_CHAT_MODEL": config.local_chat_file(),
                     "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "TOKENIZERS_PARALLELISM": "false"},
                input=json.dumps(request), text=True, capture_output=True,
                timeout=config.local_timeout(), check=True)
            result = json.loads(proc.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ValueError("Local inference unavailable") from exc
    model = result.get("model", "local")
    obs.usage("embedding" if "texts" in request else "input", result.get("tokens"), model, True)
    if "output_tokens" in result:
        obs.usage("output", result["output_tokens"], model, True)
    return result

