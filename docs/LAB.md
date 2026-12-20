# Sydney forecast lab

Use profile assignment in ap-southeast-2. Only the synthetic developer pack is intended for this lab. Two independent queues are necessary because each worker has its own SQLite database. Never point both workers at one queue.

## Mac dashboard using live AWS

Once scripts/live.py test finishes, keep live.sqlite in place. Stop any existing local server using port 8000. In the project terminal run

    bash start-aws.sh

Choose two temporary ASCII demo passwords at the prompts. Open http://127.0.0.1:8000 and log in as A. The dashboard uses forecast-lab-data. The two test jobs are in user A's history. Uploading identical bytes with the same mode reopens that run. Use B to test a fresh job. Chat is on: Bedrock is skipped and the external API configured in `.env` answers, then the local models (set USE_BEDROCK=1 once the quota is raised, or ENABLE_CHAT=0 to hide chat). Ctrl+C stops the local processes. The Mac stores session tokens and results locally. The passwords apply only during this launch. Existing sessions last up to eight hours.

The command below exercises the same Mac API with TestClient, real S3 form POST and live SQS. Run only with the Mac worker stopped. It writes to aws-results and reuses existing runs.

    .venv/bin/python scripts/live.py test

## Host

The forecast-lab-host stack has an independent EC2 database and its own S3 bucket and queues. The application archive is under forecast-host/ in the data stack bucket. No inbound ports. See AWS.md for the SSM tunnel. The first boot schedules a stop after 90 minutes. This does not recur on subsequent starts. Stop the instance when done. Disk and storage charges can continue. The Session Manager plugin is needed for interactive tunneling on the Mac. The packaged check via deploy/verify_host.py uses the SSM API directly.

## Cleanup

Both stacks have an Expiry tag for 2026-12-25. Tags do not delete resources. Before cleanup save any required evidence including the host's /var/lib/forecast results. In CloudFormation check the Outputs of forecast-lab-host and forecast-lab-data for the exact dedicated buckets. Empty only the host lab uploads, then delete the host stack and verify DELETE_COMPLETE. Then remove the corresponding archive and test uploads from the data stack bucket and delete forecast-lab-data. Deleting the host destroys the instance database. Leave other buckets and services alone. Log out using aws logout --profile assignment and sign out in the browser.

## Bedrock-first chat revision

Run `bash deploy/open-host.sh` from the Mac with port 8000 free and open http://127.0.0.1:8000. The script uses the project-local AWS Session Manager plugin under .venv/sessionmanager-bundle/bin. If the virtual environment is replaced, reinstall that plugin. The EC2 passwords differ from the Mac demo passwords. An authorized administrator can use `bash deploy/open-host.sh shell` and privately read the A login with `sudo grep '^PASSWORD_A=' /etc/forecast.env`. Keep the value out of chat and screenshots. Exit the shell when done. End the tunnel with Ctrl+C. This does not stop EC2.

With ENABLE_CHAT=1 and LOCAL_FALLBACK=1 the API tries Titan and Nova independently on every eligible question. Only SDK failures activate each corresponding CPU model. Invalid citations still fail validation. Potion embeds the current policies and the question together. SmolLM2 predicts one of five intents using constrained token scores. The application handles explicit keywords and renders limited replies from the selected run and current policies. This fallback is not general-purpose free-form chat and does not fulfill Bedrock evidence requirements.

For a new deployment run deploy/install_models.sh as administrator on the Amazon Linux 2023 instance first. It requires outbound access to PyPI and Hugging Face. Then run `.venv/bin/python deploy/release.py stage` (C01–C14 on a disposable copy of the host database) and `deploy/release.py deploy` from the Mac. Deploy backs up /opt/forecast (without the venv) and the database under /opt/forecast-backup-* on the instance, swaps in the package and restores the backup automatically if the health checks fail. Set LOCAL_FALLBACK=0 and restart forecast-api to disable only the fallback. Set ENABLE_CHAT=0 to hide chat. The original stack template starts with chat off.

## Observability

Open the private dashboard, sign in as A and select A1 or A2. Scroll to Observability. Refresh retrieves the selected run's latest 200 API requests. Choose a request and expand View trace JSON. Average stage latencies include unsuccessful attempts. Nested Bedrock and fallback bars are included in their parent stage. Do not sum them again. The status tool reads the database before retrieval and inference. API time ends at response construction and excludes browser/network time. Peak workers, retries and skipped redeliveries are calculated across the whole selected run.

In Sydney CloudWatch Logs Insights select /forecast-lab/production and a time range including the request. Paste the request ID from the timeline or the worker correlation ID below the metrics.

    fields @timestamp, @logStream, request_id, route, http, ms, stages, sid, event, attempt, ts
    | filter request_id = "0bcb15333b33db0a9349b430d697794a"
    | sort ts asc

The API writes one structured record per request with nested spans. New forecast submissions store their originating ID transactionally with tasks. Worker events resolve that ID from the durable run ID during export. Earlier jobs have no origin ID. CloudWatch timestamp is the export time. The ts field records the original event in Unix seconds. Export retries asynchronously from SQLite and may repeat events after a crash. Stream worker contains task events, not raw system journal text. Seven-day CloudWatch retention does not delete local SQLite records. Keep the database private.

Sydney on-demand estimate per million tokens from the AWS AmazonBedrock regional price list on 2026-12-20 uses Nova Micro input USD 0.037, output 0.148 and Titan Text Embeddings V2 input 0.026004. Override with approved USD_PER_MILLION_INPUT, USD_PER_MILLION_OUTPUT and USD_PER_MILLION_EMBEDDING in the host environment when needed. Estimated spend is the sum of tokens times the matching rate divided by one million. Unknown and failed usage is excluded and marked incomplete. Local counts come from the two tokenizers, including policy indexing. SmolLM2 classifies the question and generates no billable completion. EC2, storage, CloudWatch and other charges are excluded.

Evidence files are under evidence/. ec2-chat.json and ec2-worker.json are sanitized live CloudWatch samples. Run .venv/bin/python scripts/timeout_demo.py for an isolated simulated timeout and recovery with synthetic Bedrock metrics. The live Bedrock calls failed, so the calculated pricing test uses mock usage only.

Deployment uses deploy/monitoring.yaml in the forecast-lab-monitoring stack with HostRole set to the host stack's physical Role name. Run .venv/bin/python deploy/deploy_monitor.py only after the application and models are installed. Rollback point for this revision is /opt/forecast-backup-5QujFo on the host. Restore the prior API, model adapter, UI and environment together and restart forecast-api. For cleanup, disable CW_EXPORT and restart the API or stop the host. Export needed logs before deleting forecast-lab-monitoring, then remove the host and data stacks as described above.
