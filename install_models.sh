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
# Open-source chat and embedding models used when Bedrock is unavailable (labelled in every reply).
# Qwen2.5-1.5B-Instruct (Apache-2.0), bge-small-en-v1.5 (MIT). Needs about 2 GB RAM: not for t3.micro.
if [ "${SKIP_LOCAL_LLM:-0}" != "1" ]; then
  CMAKE_ARGS="${CMAKE_ARGS:-}" runtime/bin/pip install -q "llama-cpp-python==0.3.16"
  curl --retry 2 -fsSL "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf" -o qwen-chat.gguf
  curl --retry 2 -fsSL "https://huggingface.co/CompendiumLabs/bge-small-en-v1.5-gguf/resolve/d32f8c040ea3b516330eeb75b72bcc2d3a780ab7/bge-small-en-v1.5-q8_0.gguf" -o bge-embed.gguf
  printf '%s  qwen-chat.gguf\n%s  bge-embed.gguf\n' 6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e ec38e8da142596baa913124ae50550de284b6916bf59577ef2f0cb9660c2f514 | { command -v sha256sum >/dev/null && sha256sum -c - || shasum -a 256 -c -; }
fi
