#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
export PATH="$PWD/.venv/sessionmanager-bundle/bin:$PATH"
export AWS_PROFILE=assignment AWS_DEFAULT_REGION=ap-southeast-2 AWS_PAGER=""
host=$(aws cloudformation describe-stacks --stack-name forecast-lab-host --query "Stacks[0].Outputs[?OutputKey=='Instance'].OutputValue|[0]" --output text)
if [ "${1:-}" = shell ]; then
    exec aws ssm start-session --target "$host"
fi
exec aws ssm start-session --target "$host" --document-name AWS-StartPortForwardingSession --parameters '{"portNumber":["8000"],"localPortNumber":["8000"]}'
