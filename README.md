# Forecast desk

A forecast operations desk: users A and B upload a demand CSV, a worker forecasts every series with at most
eight tasks in flight, and a read-only chat assistant answers questions about the runs with cited policies.
The same code runs on a Mac and on the EC2 lab host; only the environment differs.

## Run it on a Mac

Use Python 3.13. From the repository root:

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    ./start.sh                     # API + worker, profile config/local.env

Open http://127.0.0.1:8000, choose A or B, select `GenAI_AWS_Developer_Pack/data/demand.csv` and run A1, then A2.
Stop with Ctrl+C.

The demo user buttons issue eight-hour sessions without passwords, so anyone on the machine can pick either
identity. Keep the demo on localhost. SQLite stores the queue, sessions, latest seven values per series, outcomes,
events, chat threads, reviews and traces. Identical file bytes, owner and mode reuse the original run. Input is
limited to 1 MB, up to 1,000 S#### series, 14 consecutive dates and nonnegative integer units per series.

### Chat models

Chat tries, in order:

1. Bedrock Nova Micro, if AWS credentials allow it. A refused call (such as zero quota) is not retried
   for `BEDROCK_RETRY_SECONDS` (300), so later questions go straight to the next model. `USE_BEDROCK=0`
   skips Bedrock.
2. an external OpenAI-compatible API from `.env` (Groq `openai/gpt-oss-120b` is tested),
3. Qwen2.5-1.5B-Instruct if installed and enabled (`LOCAL_CHAT=0` disables it).

If no provider can supply a verified answer, chat returns HTTP 503.

The configured LLM classifies each message before the app chooses a response. This adds an inference call, including for preferences. If classification fails, the app asks you to retry and leaves memory unchanged. Only an explicit request to remember a short reply style can save it.

Within a chat, each run has its own context. The assistant uses up to three recent turns and a summary of topics, cited policies and series references from up to 32 earlier turns. It reads current counts from the status tool.

A new chat keeps your saved reply style and asks which run you mean if you leave it out.
Replying with just a run ("A1") to "Which run?" answers the original question for that run.

Retrieval uses the local bge-small ONNX embeddings. Each reply names the models and prompt version it used, and
every reply passes the same citation and number checks whatever model wrote it.

To use the external API, put its settings in a `.env` file at the repository root. The file is gitignored and
`start.sh` reads it automatically. Never paste a key into chat, screenshots or git.

    LLM_API_BASE=https://api.groq.com/openai/v1
    LLM_API_MODEL=openai/gpt-oss-120b
    LLM_API_REASONING_EFFORT=low
    LLM_API_KEY=<your key>

Install the local models once with `MODEL_ROOT=$PWD/.models bash deploy/install_models.sh`. Add `SKIP_LOCAL_LLM=1`
to skip the 1 GB Qwen download.

## Profiles

| Where | How | Settings |
|---|---|---|
| Mac demo | `./start.sh` | `config/local.env` plus `.env` |
| Mac against the AWS data stack | `./start-aws.sh` | `scripts/live.py` reads the stack outputs |
| EC2 host | systemd runs `python forecast.py` and `uvicorn app:app` | `/etc/forecast.env` (template: `config/aws.env.example`) |

Variables already in the environment always win over profile files. A new profile is a file
`config/<name>.env`, started with `./start.sh <name>`.

## Layout

    app.py, forecast.py     entry points (API, worker); unchanged for the EC2 systemd units
    forecast_app/           the application
      config.py             every setting, read from the environment
      api.py                FastAPI app; routers in auth.py, runs.py, threads.py, review.py
      pipeline.py           CSV parsing and the forecast task;  worker.py  the 8-slot worker
      aws.py                S3 presigned upload, SQS outbox, consumer and visibility heartbeat
      storage.py            SQLite schema;  telemetry.py  traces, cost and CloudWatch export
      chat/                 assistant.py (orchestration), providers.py (Bedrock, external API, local),
                            retrieval.py, guards.py, prompts.py, local_models.py
    tests/                  pytest suite (python -m pytest -q)
    scripts/                acceptance.py (C01-C14), prompt_compare.py, report.py, timeout_demo.py,
                            check_access.py, live.py
    deploy/                 CloudFormation templates, package_app.py, release.py, CI buildspec, host checks
    docs/                   ARCHITECTURE.md, AWS.md, LAB.md, SUBMISSION.md
    evidence/               saved results and reports

## Verification

    .venv/bin/python -m pytest -q
    FORECAST_PROFILE=local PASSWORD_A=x PASSWORD_B=y .venv/bin/python scripts/acceptance.py   # C01-C14 on a DB copy
    .venv/bin/python scripts/report.py --check

With local Qwen, Chrome and the Playwright Python package installed, run `.venv/bin/python -m scripts.check_ui`
to check C07 and polling recovery in a browser against a temporary database.

Run `FORECAST_PROFILE=local .venv/bin/python -m scripts.check_intents` for live model checks using sample messages. Hosted calls can incur charges.

The integration tests use temporary databases and the supplied checker. They measure overlapping starts and
completions, and check retry sequences, duplicate handling, invalid uploads and cross-user access. The tests
never read `.env`. `SAVE_LOCAL_RESULTS=1` copies the test CSVs to local-results/. These are local results only:
A1 must still run on AWS.

## Assignment status

See [docs/SUBMISSION.md](docs/SUBMISSION.md) for the evidence index, results, known limitations and rollback
point, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the diagram and [docs/AWS.md](docs/AWS.md) for the cloud
deployment.

AI-assisted code and documentation (Codex, Claude Code). The supplied inputs and checker are unchanged. Bedrock
on-demand quotas for Nova Micro and Titan V2 are 0 in the sandbox account; the DevOps follow-up is pending.
Confirm the approved sandbox before cloud work.
