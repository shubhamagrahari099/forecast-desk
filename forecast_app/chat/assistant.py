"""Read-only assistant: answer one question about one run, or draft a review recommendation.

Status comes from the authorised status tool, never from model memory. Every answer, whichever
provider wrote it, must pass citation and number checks.
"""
import json
import logging

from .. import config
from .. import telemetry as obs
from . import guards, prompts, providers, retrieval


# User asks a question
#          ↓
# Understand the request
#          ↓
# Get forecast information
#          ↓
# Find relevant policies
#          ↓
# Ask an AI model
#          ↓
# Validate the answer
#          ↓
# Return the response


def retry_policy():
    """Explain general rules without implying that any particular run is eligible."""
    rules = dict(retrieval.current_rules())
    ids = guards.required_policies("retry")
    if not all(rules.get(key) for key in ids):
        raise ValueError("Retry policies unavailable")
    return {"answer": " ".join(rules[key] for key in ids),
            "sources": {key: rules[key] for key in ids}}


def ask(run, question, info, context):
    kind = context["intent"]
    with obs.stage("retrieval") as span:
        rules, embed_provider = retrieval.retrieve(question)
        span.update(provider=embed_provider)
    required = guards.required_policies(kind)
    rules.sort(key=lambda r: r[0] not in required)          # required policies always in the top 3
    retrieved = {k: v for k, v, _ in rules[:3]}
    span["ids"] = list(retrieved)
    payload = dict(question=question, run=run, status=info, rules=retrieved, **context)
    version = config.chat_prompt()
    system = prompts.system(version)
    if kind == "retry":
        system += prompts.RETRY_POLICY
    used = {"prompt": None}

    def nova():
        return json.loads(providers.converse(system, json.dumps(payload), 350)), retrieved

    def accept(value, source):
        if not isinstance(value, dict):
            return False
        reason = guards.rejection(value, info, retrieved, question, required, kind)
        if reason is None:
            return True
        obs.bind(fallback_rejected=f"{source}:{reason}")
        logging.warning("%s reply failed %s check (cited %s, retrieved %s), trying next model",
                        source, reason, value.get("citations"), list(retrieved))
        return False

    def fallback():
        if providers.api_configured():
            try:
                value, label = providers.api_chat(system, json.dumps(payload), providers.reply_schema(list(retrieved)))
                if accept(value, "API"):
                    used["prompt"] = version
                    return (value, retrieved), label
            except ValueError as exc:
                logging.warning("%s, trying local model", exc)
        if config.local_chat() and providers.local_llm():
            try:
                result = providers.local(generate=as_text(run, question, info, retrieved, context),
                                         system=prompts.SYSTEM_V2 + prompts.LOCAL_HINTS +
                                         (prompts.RETRY_POLICY if kind == "retry" else ""),
                                         citations=list(retrieved))
                if accept(result["value"], "Local model"):
                    used["prompt"] = prompts.LOCAL_PROMPT
                    return (result["value"], retrieved), result["model"]
            except ValueError:
                logging.warning("Local model unavailable")
        raise ValueError("No verified chat response")

    with obs.stage("llm") as span:
        (out, sources), chat_provider = providers.primary_or_local(nova, fallback, config.chat_model())
        span.update(provider=chat_provider, ids=list(sources))
    if chat_provider == "Bedrock":
        if not accept(out, "Bedrock"):
            raise ValueError("Unverified Bedrock response")
        used["prompt"] = version
    answer, ids = out["answer"], out["citations"]
    obs.bind(citations=ids)
    reply = {"answer": answer, "sources": {i: sources[i] for i in ids},
             "chat_model": chat_provider, "embedding_model": embed_provider}
    if used["prompt"]:
        reply["prompt"] = used["prompt"]
    return reply


def as_text(run, question, info, retrieved, context):
    """Plain-text facts for the small on-host model, which handles prose better than JSON."""
    lines = [f"Question: {question}",
             f"Run: {run} ({info.get('mode', '')})",
             f"Status: {info['status']}. {info['success']} successful, {info['failed']} failed, "
             f"{info['running']} running, {info['pending']} pending out of {info['total']}."]
    lines += [f"Failed series: {e['sid']}, {e['error']}, after {e['attempts']} attempts." for e in info["errors"][:5]]
    lines += ["Policies you may cite:"] + [f"{k}: {v}" for k, v in retrieved.items()]
    if context.get("summary"):
        lines.append("Thread summary: " + context["summary"])
    lines += [f"Earlier question: {t['question']} Answer: {t['answer']}" for t in context.get("recent", [])]
    lines.append("Reply style: one short sentence." if context.get("short") else "Reply style: brief and plain.")
    return "\n".join(lines)


def recommend(evidence, actions):
    """Pick one of the fixed manual-review actions. Anything else is rejected."""
    def nova():
        return providers.converse(prompts.REVIEW, json.dumps(dict(evidence, actions=actions)), 80).strip()

    def fallback():
        if providers.api_configured():
            try:
                schema = {"type": "object", "required": ["recommendation"], "additionalProperties": False,
                          "properties": {"recommendation": {"type": "string", "enum": list(actions)}}}
                value, label = providers.api_chat(prompts.REVIEW, json.dumps(dict(evidence, actions=actions)), schema)
                return value["recommendation"], label
            except (ValueError, KeyError, TypeError) as exc:
                logging.warning("%s, trying local model", exc)
        if config.local_chat() and providers.local_llm():
            result = providers.local(choose=dict(evidence), system=prompts.REVIEW, actions=list(actions))
            return result["value"], result["model"]
        raise ValueError("No review model available")

    with obs.stage("llm", ids=list(evidence["policies"])):
        choice, provider = providers.primary_or_local(nova, fallback, config.chat_model())
    if choice not in actions:
        raise ValueError("Invalid model choice")
    return choice, config.chat_model() if provider == "Bedrock" else provider
