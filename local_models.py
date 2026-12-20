"""Isolated CPU fallback. No network access or AWS calls."""
from pathlib import Path
import json
import sys
import os

root = Path(os.environ.get("MODEL_ROOT","/opt/forecast-models"))


def embed(texts):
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
    return dict(value=result,tokens=count)


def classify(text,actions=None):
    from tokenizers import Tokenizer
    import numpy as np
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    model = ort.InferenceSession(str(root / "chat.onnx"),opts,providers=["CPUExecutionProvider"])
    tok = Tokenizer.from_file(str(root / "chat-tokenizer.json"))
    labels = ["status","method","failure","retry","other"]
    prompt = """<|im_start|>system
Classify this follow-up about the current forecast. Reply with one digit. 1 current counts or completion, 2 calculation method, 3 failed series, 4 retry limits, 5 unsupported or financial questions.<|im_end|>
<|im_start|>user
""" + text[:180] + "<|im_end|>\n<|im_start|>assistant\n"
    if actions:
        labels=actions
        prompt=("Choose the safest manual review recommendation. Return a number.\n"+
                "\n".join(f"{i+1}. {a}" for i,a in enumerate(actions))+"\n"+text[:300]+"\nChoice: ")
    ids = np.array([tok.encode(prompt,add_special_tokens=False).ids],dtype=np.int64)
    inputs = {"input_ids":ids,"attention_mask":np.ones_like(ids),
              "position_ids":np.arange(ids.size,dtype=np.int64)[None,:]}
    feed = {}
    for arg in model.get_inputs():
        if arg.name.startswith("past_key_values"):
            feed[arg.name] = np.zeros((1,arg.shape[1],0,arg.shape[3]),dtype=np.float32)
        else:
            feed[arg.name] = inputs[arg.name]
    logits = model.run(["logits"],feed)[0][0,-1]
    choices = [tok.encode(str(i),add_special_tokens=False).ids[-1] for i in range(1,len(labels)+1)]
    return dict(value=labels[int(np.argmax(logits[choices]))],tokens=int(ids.size))


if __name__ == "__main__":
    request = json.load(sys.stdin)
    print(json.dumps(embed(request["texts"]) if "texts" in request else classify(request["question"],request.get("actions"))))
