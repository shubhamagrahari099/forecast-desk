# Forecast desk

Local macOS development demo. Use Python 3.13. From the assignment directory run

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    sh start.sh

Open http://127.0.0.1:8000 and choose A or B. Select GenAI_AWS_Developer_Pack/data/demand.csv and run A1, then A2. Refresh to see the latest run. Select earlier runs from the dropdown. Stop with Ctrl+C. Keep the worker running during processing.

The demo user buttons issue eight-hour sessions without passwords. Anyone on the machine can select either identity. Keep this demo on localhost. SQLite stores the queue, sessions, latest seven values per series, outcomes and events. Identical file bytes, owner and mode reuse the original run. Input is limited to 1 MB, up to 1,000 S#### series, 14 consecutive dates and nonnegative integer units per series.

A single worker processes batches of up to eight. A small artificial delay makes polling visible. A2 uses faults.json. A retained queue row simulates lost acknowledgement after the S0006 commit. Duplicate deliveries skip committed results. A failed task stays in SQLite for review. Events use Unix seconds.

## Chat on the Mac

    export LLM_API_BASE=https://api.groq.com/openai/v1   # Groq (default base is xAI)
    export LLM_API_MODEL=openai/gpt-oss-120b
    export LLM_API_REASONING_EFFORT=low
    read -rs LLM_API_KEY && export LLM_API_KEY             # paste the key; it is not echoed
    bash start-demo.sh

This runs local mode with AWS credentials disabled, so Bedrock is skipped. Chat then tries the external API (if configured), then the local Qwen2.5-1.5B model, then SmolLM2 guided replies. Retrieval uses the local bge-small ONNX model. Each reply names the models it used. install_models.sh installs the local models (SKIP_LOCAL_LLM=1 skips Qwen).

## Verification

    SAVE_LOCAL_RESULTS=1 .venv/bin/python -m pytest -qs
    .venv/bin/python GenAI_AWS_Developer_Pack/check_results.py A1 local-results/A1.csv
    .venv/bin/python GenAI_AWS_Developer_Pack/check_results.py A2 local-results/A2.csv

The integration test uses a temporary database and the supplied checker. It measures overlapping starts and completions and checks retry sequences, duplicate handling, invalid uploads and cross-user access. The optional export replaces local test CSVs. These are local results only. A1 must still run on AWS.

## Assignment status

See [SUBMISSION.md](SUBMISSION.md) for the evidence index, results, known limitations and rollback point, and [ARCHITECTURE.md](ARCHITECTURE.md) for the diagram. `python report.py --check` recomputes peak concurrency, attempts, reconciliation and the prompt comparison from evidence/.


AI-assisted code and documentation generated with Codex. The supplied inputs and checker are unchanged. Pending account verification in CloudShell and Bedrock Workbench HTTP 400 on Nova Micro need follow-up with DevOps. Confirm the approved sandbox before cloud work. See [AWS deployment](AWS.md) for the optional cloud mode, prerequisites and remaining live validation.
