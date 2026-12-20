#!/bin/bash
set -eu
root="${MODEL_ROOT:-/opt/forecast-models}"
mkdir -p "$root"
cd "$root"
python3 -m venv runtime
runtime/bin/pip install -q numpy safetensors tokenizers==0.21.4 onnxruntime
base=https://huggingface.co/HuggingFaceTB/SmolLM2-135M-Instruct/resolve/12fd25f77366fa6b3b4b768ec3050bf629380bac
curl --retry 2 -fsSL "$base/onnx/model_quantized.onnx" -o chat.onnx
curl --retry 2 -fsSL "$base/tokenizer.json" -o chat-tokenizer.json
echo 'ecc1a19eece6494e2963cf74f78ace35916e8d0b803168ddd41db00979f18e39  chat.onnx' | sha256sum -c -
for f in model.safetensors tokenizer.json; do
 curl --retry 2 -fsSL "https://huggingface.co/minishlab/potion-base-2M/resolve/389b9f64be5aa4ae7a6bc6fe95ef20ce485ae5da/$f" -o "$f"
done
echo 'f95ffde02ad06f63ae38eb9d400038cd5ccaf8411ec3cb650c6025113f96cbb8  model.safetensors' | sha256sum -c -
check() { command -v sha256sum >/dev/null && sha256sum -c - || shasum -a 256 -c -; }
# bge-small-en-v1.5 embeddings (MIT, quantized ONNX). Runs on onnxruntime, fine on a t3.micro.
bge=https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/ea104dacec62c0de699686887e3f920caeb4f3e3
curl --retry 2 -fsSL "$bge/onnx/model_quantized.onnx" -o bge-embed.onnx
curl --retry 2 -fsSL "$bge/tokenizer.json" -o bge-tokenizer.json
printf '%s  bge-embed.onnx\n%s  bge-tokenizer.json\n' \
  6c9c6101a956d62dfb5e7190c538226c0c5bb9cb27b651234b6df063ee7dbfe4 \
  d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66 | check
# Optional on-host chat model: Qwen2.5-1.5B-Instruct (Apache-2.0) via llama.cpp. Needs about 2 GB RAM
# and a compiler. Skip on a t3.micro with SKIP_LOCAL_LLM=1 and use the external chat API instead.
if [ "${SKIP_LOCAL_LLM:-0}" != "1" ]; then
  runtime/bin/pip install -q "llama-cpp-python==0.3.16"
  curl --retry 2 -fsSL "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf" -o qwen-chat.gguf
  echo '6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e  qwen-chat.gguf' | check
fi
