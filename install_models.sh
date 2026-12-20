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
