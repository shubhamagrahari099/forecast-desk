# Forecast Desk on AWS

The AWS path uses one EC2 instance with two systemd services and SQLite on encrypted root EBS. A reboot preserves the database. Terminating or replacing the instance loses it. The shared instance role allows both processes to access the same bucket prefix, queue and models. Use separate task roles and shared storage before scaling out.

## Before spending credits

Ask DevOps for the assigned sandbox, approved prefix and expiry, VPC and subnet with existing outbound connectivity to AWS and PyPI, approved AL2023 x86_64 AMI with Python 3.13 packages and SSM agent, and an existing same-region artifact bucket. Use an approved temporary AWS CLI profile and Session Manager plugin on your Mac. CloudShell is optional. Do not put credentials in the repository. Get approval for the instance, storage, networking and model use. The template assumes commercial AWS regions and direct regional model IDs. Confirm model availability with DevOps before enabling chat. Inference profiles require separate model IDs and IAM resources.

Set AWS_PROFILE and AWS_DEFAULT_REGION in your terminal. Run from the project directory.

    .venv/bin/python scripts/check_access.py

For optional metered model checks, export approved CHAT_MODEL and EMBED_MODEL values first. The template defaults are amazon.nova-micro-v1:0 and amazon.titan-embed-text-v2:0. This code uses Titan V2's normalized embedding format.

    .venv/bin/python scripts/check_access.py --bedrock

The checks print sanitized outcomes. Record failures and notify DevOps. A failed Bedrock check can be investigated while the forecasting services run with chat disabled.

## Deployment after approval

Set PREFIX, EXPIRY, VPC, SUBNET, AMI and ARTIFACT_BUCKET from DevOps. Use a new dedicated stack name. Review the change set before executing it.

    .venv/bin/python -m pytest -qs
    DIGEST=$(.venv/bin/python deploy/package_app.py)
    aws s3 cp forecast.zip "s3://$ARTIFACT_BUCKET/$PREFIX/$DIGEST.zip"
    aws cloudformation deploy --template-file deploy/stack.yaml --stack-name "$PREFIX-forecast" \
      --capabilities CAPABILITY_IAM --no-execute-changeset --tags Expiry="$EXPIRY" \
      --parameter-overrides Prefix="$PREFIX" Expiry="$EXPIRY" Vpc="$VPC" Subnet="$SUBNET" \
        Image="$AMI" ArtifactBucket="$ARTIFACT_BUCKET" Digest="$DIGEST"

Review the generated change set in CloudFormation and execute only the approved changes. A completed stack alone does not prove the bootstrap succeeded. Set INSTANCE from the stack Instance output. Open a private Session Manager shell.

    aws ssm start-session --target "$INSTANCE"

On EC2 check startup. Keep passwords private and out of screenshots, terminal recordings and chat. Have the administrator distribute the generated per-user passwords from /etc/forecast.env through an approved secret channel.

    sudo cloud-init status --wait
    sudo systemctl status forecast-api forecast-worker
    curl -fsS http://127.0.0.1:8000/config

On your Mac start a tunnel with local port 8000 free.

    aws ssm start-session --target "$INSTANCE" --document-name AWS-StartPortForwardingSession \
      --parameters '{"portNumber":["8000"],"localPortNumber":["8000"]}'

Open http://127.0.0.1:8000 exactly. The bucket accepts POST from this origin only. Use the assigned password. Upload demand.csv, refresh while polling, then save A1 results and worker logs for the checker. A2 injects test failures only. Do not expose the HTTP server publicly.

## How it works

The API signs a five-minute S3 POST for one user-specific key, limited to 1 MB. The browser uploads directly. FastAPI reads back the caller's object, validates the CSV and atomically creates the run, tasks and outgoing queue rows. The worker publishes batches of up to ten, clearing only successful sends. A crash can repeat a send. The worker checks durable task status on every receipt and acknowledges SQS after the result commits. Eight threads share one worker. A2 business failures are quarantined in SQLite after three attempts. Undeliverable messages redrive to the SQS dead-letter queue after eight receives. Inspect both queues if progress stalls. The 60-second visibility period is for short forecasts. While a task runs the worker resets its visibility to 60 seconds every VISIBILITY_HEARTBEAT seconds (default 20), so a three-minute job is not redelivered and a crashed worker releases it within one period.

For approved chat testing, run the following inside the private EC2 session. The environment file is trusted root-generated configuration. Do not enable tracing.

    cd /opt/forecast
    sudo sh -c 'set -a; . /etc/forecast.env; exec venv/bin/python scripts/check_access.py --bedrock'

After both pass and model use is approved, edit ENABLE_CHAT to 1 using sudoedit /etc/forecast.env and restart forecast-api. Refresh the dashboard. Chat reads the selected run and three recent turns and retrieves three current rules by local vector similarity. The first question embeds all current rules. Restart after runbook changes. A model error or invalid citation returns a recoverable error. The model has no mutation tools. Citation membership does not prove semantic correctness. Chat threads, the saved preference, C01–C14 and human review are implemented; see SUBMISSION.md for outcomes and the Bedrock blocker.

## Chat fallback when Bedrock is blocked

The host can answer chat through an external OpenAI-compatible API (Groq gpt-oss-120b here; xAI Grok also works) and retrieve rules with a local bge-small ONNX model. Neither needs more memory than a t3.micro has. Get DevOps approval for the external API first. In the private SSM shell:

    cd /opt/forecast
    sudo SKIP_LOCAL_LLM=1 MODEL_ROOT=/opt/forecast-models bash deploy/install_models.sh
    sudoedit /etc/forecast.env      # add the lines below; keep the file root-only

    LOCAL_FALLBACK=1
    LLM_API_BASE=https://api.groq.com/openai/v1
    LLM_API_MODEL=openai/gpt-oss-120b
    LLM_API_REASONING_EFFORT=low
    LLM_API_KEY=<key from console.groq.com, never committed or pasted into chat>

Then deploy the revision with `deploy/release.py stage` and `deploy/release.py deploy` from the Mac, which runs C01–C14 on a disposable copy first, or restart forecast-api after copying the files. Outbound HTTPS to the API host uses the security group's default egress. The key appears only in the Authorization header, never in logs, traces or CloudWatch.

## Operations

GitHub Actions runs tests and packaging on push and pull request once committed to a private GitHub repository. No automatic AWS deployment. Keep the prior archive and digest. User data runs on first boot only. For revisions, back up SQLite and deploy the verified archive through SSM with services stopped, keeping the previous code for rollback. Updating only user data does not reinstall the app.

Before cleanup, export results, logs and any required evidence. Remove only your uploads from the dedicated input bucket, then delete the dedicated CloudFormation stack and verify deletion. Remove only the versioned archive you uploaded from the shared artifact bucket. Leave shared infrastructure intact.
