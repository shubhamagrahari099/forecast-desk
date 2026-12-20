#!/bin/bash
set -eu
cd "$(dirname "$0")"
# Isolated Mac demo. Force credential lookup to fail rather than using personal credentials.
export MODEL_ROOT="$PWD/.models" LOCAL_FALLBACK=1 ENABLE_CHAT=1 FORECAST_MODE=local
export AWS_DEFAULT_REGION=ap-southeast-2 AWS_EC2_METADATA_DISABLED=true
export AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null
unset AWS_PROFILE AWS_DEFAULT_PROFILE AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CONTAINER_CREDENTIALS_RELATIVE_URI AWS_CONTAINER_CREDENTIALS_FULL_URI AWS_WEB_IDENTITY_TOKEN_FILE AWS_ROLE_ARN
export CHAT_MODEL=amazon.nova-micro-v1:0 EMBED_MODEL=amazon.titan-embed-text-v2:0 CW_EXPORT=0
if [ ! -e "$MODEL_ROOT/runtime/bin/python" ] || [ ! -e "$MODEL_ROOT/tokenizer.json" ]; then
  bash install_models.sh
fi
exec bash start.sh
