"""Isolated local models used when Bedrock is unavailable. No network access or AWS calls.

chat:  Qwen2.5-1.5B-Instruct (Apache-2.0, GGUF Q4_K_M) via llama.cpp, JSON-schema constrained.
embed: bge-small-en-v1.5 (MIT, quantized ONNX) via onnxruntime, so it also runs on a t3.micro;
       Potion 2M if those files are missing."""
from pathlib import Path
import json
import sys
import os

root = Path(os.environ.get("MODEL_ROOT","/opt/forecast-models"))


# LOCAL_CHAT_MODEL swaps the chat GGUF (e.g. a larger model on a bigger host); its label follows the file.
CHAT_FILE = os.environ.get("LOCAL_CHAT_MODEL", "qwen-chat.gguf")
EMBED_FILE = "bge-embed.onnx"
EMBED_TOKENIZER = "bge-tokenizer.json"
CHAT_NAME = ("Qwen2.5-1.5B-Instruct" if CHAT_FILE == "qwen-chat.gguf" else Path(CHAT_FILE).stem) + " (local)"
EMBED_NAME = "bge-small-en-v1.5 (local)"


def llama(name, **kw):
    from llama_cpp import Llama
    return Llama(model_path=str(root / name), n_threads=max(1, (os.cpu_count() or 2) - 1),
                 verbose=False, **kw)


def embed(texts):
    if (root / EMBED_FILE).exists() and (root / EMBED_TOKENIZER).exists():
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        model = ort.InferenceSession(str(root / EMBED_FILE), opts, providers=["CPUExecutionProvider"])
        tok = Tokenizer.from_file(str(root / EMBED_TOKENIZER))
        tok.enable_truncation(512)
        names = {i.name for i in model.get_inputs()}
        result, count = [], 0
        for text in texts:
            ids = np.array([tok.encode(text).ids], dtype=np.int64)
            count += ids.size
            feed = {"input_ids": ids, "attention_mask": np.ones_like(ids)}
            if "token_type_ids" in names:
                feed["token_type_ids"] = np.zeros_like(ids)
            vector = model.run(None, feed)[0][0, 0].astype(np.float32)   # CLS pooling, as bge specifies
            result.append((vector / max(float(np.linalg.norm(vector)), 1e-9)).tolist())
        return dict(value=result, tokens=count, model=EMBED_NAME)
    return potion(texts)


def generate(system, payload, citations=None, max_tokens=300, schema=None, examples=None):
    """One grounded reply. The schema only allows retrieved policy IDs as citations."""
    model = llama(CHAT_FILE, n_ctx=4096, n_gpu_layers=-1)
    if schema is None:
        schema = {"type": "object", "required": ["answer", "citations"], "additionalProperties": False,
                  "properties": {"answer": {"type": "string"},
                                 "citations": {"type": "array", "items": {"type": "string", "enum": citations}}}}
        if not citations:
            schema["properties"]["citations"] = {"type": "array", "maxItems": 0}
    messages = [{"role": "system", "content": system}]
    for text, label in (examples or {}).items():
        messages.append({"role": "user", "content": text})
        messages.append({"role": "assistant", "content": json.dumps(dict(label=label))})
    messages.append({"role": "user", "content": payload if isinstance(payload, str) else json.dumps(payload)})
    out = model.create_chat_completion(
        messages=messages,
        response_format={"type": "json_object", "schema": schema},
        temperature=0.0, max_tokens=max_tokens, seed=0)
    usage = out.get("usage", {})
    return dict(value=json.loads(out["choices"][0]["message"]["content"]),
                tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                model=CHAT_NAME)


def choose(system, payload, actions):
    model = llama(CHAT_FILE, n_ctx=4096, n_gpu_layers=-1)
    schema = {"type": "object", "required": ["recommendation"], "additionalProperties": False,
              "properties": {"recommendation": {"type": "string", "enum": list(actions)}}}
    out = model.create_chat_completion(
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": json.dumps(payload)}],
        response_format={"type": "json_object", "schema": schema}, temperature=0.0, max_tokens=60, seed=0)
    usage = out.get("usage", {})
    return dict(value=json.loads(out["choices"][0]["message"]["content"])["recommendation"],
                tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                model=CHAT_NAME)


def potion(texts):
    import numpy as np
    from safetensors.numpy import load_file
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    vectors = load_file(str(root / "model.safetensors"))["embeddings"]
    count=0
    result = []
    for text in texts:
        ids = tokenizer.encode(text, add_special_tokens=False).ids
        ids = [i for i in ids if i < len(vectors)]
        if not ids:
            raise ValueError("No recognized tokens")
        count+=len(ids)
        vector = vectors[ids].astype(np.float32).mean(axis=0)
        result.append((vector / max(float(np.linalg.norm(vector)), 1e-9)).tolist())
    return dict(value=result,tokens=count,model="Potion 2M")


if __name__ == "__main__":
    request = json.load(sys.stdin)
    if "texts" in request:
        result = embed(request["texts"])
    elif "generate" in request:
        result = generate(request["system"], request["generate"], request.get("citations"),
                          schema=request.get("schema"), examples=request.get("examples"))
    elif "choose" in request:
        result = choose(request["system"], request["choose"], request["actions"])
    else:
        raise ValueError("Unknown local model request")
    print(json.dumps(result))
