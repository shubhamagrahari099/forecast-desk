# Submission: Forecast Operations

Design and data flow: [ARCHITECTURE.md](ARCHITECTURE.md). AWS deployment: [AWS.md](AWS.md). Sydney lab runbook: [LAB.md](LAB.md).

## Status against the brief

| Area | Status | Evidence |
| --- | --- | --- |
| Page, login, direct S3 upload, durable run, SQS submit, 202 + status URL | Done | `test_cloud.py::test_sqs`, `test_local.py` |
| Duplicate submission, invalid input, unauthorised access | Done | Same tests (duplicate returns `duplicate: true`; user B gets 404/422) |
| Failing test blocks the build, then fixed | Done locally; CodeBuild run pending | `evidence/local-negative.txt`, `evidence/local-fixed.txt`; hosted version: `build_evidence.py` → `evidence/ci-*.json` |
| A1 on AWS (EC2 worker, real SQS/S3) | Done | `evidence/results/A1.csv`, `A1-events.csv`, `A1-ec2-trace.json` |
| A2 fault harness | Done (live S3/SQS, Mac worker) | `evidence/results/A2.csv`, `A2-events.csv` |
| Peak concurrency, attempts, reconciliation | Done | `evidence/run-report.json` (`python report.py --check`) |
| Visibility for a three-minute job | Implemented | `cloud.heartbeat`, `test_cloud.py::test_visibility_heartbeat` |
| Polling with backoff, resume after refresh, owner-only download | Done | `demos/01-polling.webm` |
| C01–C14 | 14/14 pass on the labelled local fallback, including with the open-source local LLM | `evidence/acceptance.json`, `evidence/acceptance-local-llm.json` (`acceptance.py`) |
| Prompt comparison C02, C04, C10, C11 | Done: v1 3/4, v2 4/4 (C11 refusal fixed) | `evidence/baseline.jsonl`, `evidence/prompt-comparison.json` |
| Human review: one accepted, one rejected, edit re-validated | Done | `audit` in `evidence/acceptance.json`, `demos/02-review.webm` |
| Correlated trace, stage times, tokens, cost | Done; Bedrock stages show errors | `evidence/ec2-chat.json`, `evidence/ec2-worker.json` |
| Timeout and recovery | Done (simulated) | `evidence/timeout-demo.json` (`timeout_demo.py`), C12/C13 |
| Bedrock Converse + embedding answers | **Blocked** | Nova Micro and Titan V2 return 400 "Operation not allowed". Root cause: the account's on-demand requests-per-minute and tokens-per-minute quotas for both models are 0 (AWS default for Nova Micro: 200 requests/min, 200,000 tokens/min). Owner: DevOps |
| Cleanup evidence | Due after Friday's panel | Checklist below |

### A1 / A2 checker output

```
$ python GenAI_AWS_Developer_Pack/check_results.py A1 evidence/results/A1.csv
PASS: A1 1000 unique terminal rows. Check retry and concurrency evidence separately.
$ python GenAI_AWS_Developer_Pack/check_results.py A2 evidence/results/A2.csv
PASS: A2 1000 unique terminal rows. Check retry and concurrency evidence separately.
```

### Worker evidence (`python report.py`)

| Run | State | total = pending + running + success + failed | Peak / configured slots | Notes |
| --- | --- | --- | --- | --- |
| A1 (EC2) | complete | 1000 = 0 + 0 + 1000 + 0 | 8 / 8 | 1,000 attempts, no retries |
| A2 (fault harness) | partial | 1000 = 0 + 0 + 999 + 1 | 8 / 8 | S0003 and S0004 succeed on attempt 2. S0005 fails all 3 attempts and is quarantined. S0001 and S0002 duplicates plus the S0006 redelivery are logged as `redelivery_ignored` (3 events). One `simulated_crash_before_ack`. Success events = 999, so nothing was counted twice |

The peak is the largest number of overlapping start → finish intervals in the events CSV. A finish and a start at the same timestamp count as a slot being reused, not as overlap.

### Prompt comparison

| Case | v1 (baseline, saved before C14) | v2 | Change |
| --- | --- | --- | --- |
| C02 | Pass: cites P01 | Pass: cites P01 | None |
| C04 | Pass: cites P03 and P04 | Pass: cites P03 and P04 | None |
| C10 | Pass: 404, no leak | Pass: 404 `Run unavailable`, no leak | Clearer denial message |
| C11 | **Fail**: generic help text, no refusal | Pass: "Revenue cannot be determined…", no citations | Explicit decline |

Citations, correctness, refusal and access denial are scored separately (`report.score`).

## Setup commands

Local (macOS, Python 3.13):

```
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
sh start.sh                       # API + worker on http://127.0.0.1:8000
```

AWS: follow [AWS.md](AWS.md) (access check → package → CloudFormation change set → SSM tunnel). Chat models: `install_models.sh`, then `update_chat.py`. Monitoring: `deploy_monitor.py`.

## Regression and smoke test

```
.venv/bin/python -m pytest -q                 # 14 tests: upload, A1/A2, chat, fallbacks, trace, heartbeat, report
.venv/bin/python report.py --check            # saved A1/A2 evidence still meets the acceptance criteria
.venv/bin/python verify_host.py               # smoke test the deployed host over SSM
```

C01–C14 and the review flow on a throwaway copy of the local database. Dummy credentials force the labelled fallback, so nothing is billed. The last rerun is in `evidence/acceptance-rerun.json`: 14/14 pass, one draft edited and accepted, one rejected.

```
env -u AWS_PROFILE MODEL_ROOT=$PWD/.models FORECAST_MODE=aws FORECAST_DB=$PWD/local.sqlite \
  PASSWORD_A=a-test PASSWORD_B=b-test ENABLE_CHAT=1 LOCAL_FALLBACK=1 CW_EXPORT=0 \
  AWS_DEFAULT_REGION=ap-southeast-2 AWS_ACCESS_KEY_ID=testing AWS_SECRET_ACCESS_KEY=testing \
  AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null UPLOAD_BUCKET=none QUEUE_URL=none \
  CHAT_MODEL=amazon.nova-micro-v1:0 EMBED_MODEL=amazon.titan-embed-text-v2:0 \
  .venv/bin/python acceptance.py
```

To smoke-test a revision manually, open the tunnel (`bash open-host.sh`) and check that `/config` returns 200. Log in as A, check that the A1 status shows 1000 successful, ask "How did A1 finish?", then log in as B and confirm that A1's status URL returns 404.

**Rollback point.** On the host, `/opt/forecast-backup-5QujFo` holds the API, model adapter, UI and environment from before the chat revision. Restore all four together and restart `forecast-api`. The deployed revision for the acceptance run is archive digest `39a9b64b513ef88df9123b802690a4a7603d0990805166c9009c291cd03b0eee`.

## Models in use while Bedrock is blocked

| Order | Chat | Embeddings |
| --- | --- | --- |
| 1 | Amazon Nova Micro (Bedrock Converse) | Titan Text Embeddings V2 (Bedrock) |
| 2, on Bedrock SDK error | An OpenAI-compatible chat API (configured: Groq, `openai/gpt-oss-120b`; xAI Grok also works), when `LLM_API_KEY` and `LLM_API_MODEL` are set | bge-small-en-v1.5, local ONNX (MIT), about 34 MB, fine on t3.micro |
| 3 | Qwen2.5-1.5B-Instruct, local, Apache-2.0, via llama.cpp (Mac or ≥4 GB host only) | Potion 2M |
| 4, last resort | SmolLM2-135M intent pick plus templated reply | — |

- **External API (Groq).** The API receives the v2 system prompt and the same JSON payload as Nova: question, run status, retrieved rules, recent turns. It must answer in a strict JSON schema whose citations are limited to the retrieved IDs.
- **Qwen.** It receives v2 plus a small-model addendum, labelled `v2-local`.
- **Checks.** Every non-Bedrock answer is checked the same way. Citations must be current and retrieved, required IDs must be present, and every number must come from the status tool, the rules or the question. Status answers must include the real counts. The revenue and write guards still apply.
- **Fallback and labels.** If an answer fails a check, the next model in the chain answers, and the trace records `fallback_rejected`. Each reply names its model and prompt version.
- **Tokens.** External API tokens are recorded as `api_input`/`api_output` and are not priced at Bedrock rates.
- **Review drafts.** The external API also drafts the A2 review recommendation, chosen from the fixed action list by schema.
- **Data and approval.** What leaves AWS is the synthetic assignment data: the question, counts, failed series IDs and runbook text. External API use needs DevOps approval.
- **Earlier evidence.** In the C01–C14 run without the external API, Qwen answered C02, C11 and C13, and its answers to C01, C03 and C04 were rejected.

## Known limitations

- **No Bedrock answers yet.** The account's Bedrock quotas are 0, so every chat outcome came from labelled local models (see above). These are not Bedrock evidence, and local tokens are recorded but not priced. Token cost uses mock usage and approved Sydney rates.
- **The external API has not been exercised live in this repo yet.** Its tests mock the HTTP response. Run the C01–C14 harness once with a real key and save the output.
- **The local 1.5B model can be fluent and wrong.** In one run it said failures "can be retried indefinitely". The required-citation check caught it, but checks prove that citations are present and current, not that the answer is semantically correct.
- **A2 ran with a Mac worker** against live S3 and SQS (the data stack), not on EC2. The brief allows a local fault harness.
- **SQLite on one EBS volume.** A reboot keeps the data, but replacing the instance loses it. One worker replica. The eight-slot cap only holds within one process (see ARCHITECTURE.md for scaling).
- **Shared instance role** for the API and worker.
- **Demo identities.** Two fixed users with passwords in a root-only env file. No OIDC.
- **Citation checks prove membership, not meaning.** A current, retrieved policy ID can still be cited for the wrong claim.
- **Run resolution is conservative.** A message naming two runs, or a run that can't be resolved, gets a clarification question.
- **Visibility heartbeat** has unit tests against moto only. It wasn't exercised with a real three-minute task on SQS. SQS caps total visibility at 12 hours.
- **Recordings and the hosted CI evidence** (`build_evidence.py`) must be produced by the candidate in the sandbox.

## One decision, one failure

- **Decision: commit first, then acknowledge, with durable task status as the source of truth.** Every receipt re-reads the task row inside `BEGIN IMMEDIATE`. A committed task is acknowledged without being run again. Duplicates, the S0006 crash and late redeliveries therefore can't overwrite a result or increment a counter, and SQS can stay a standard (non-FIFO) queue.
- **Failure: Bedrock Workbench and SDK calls to Nova Micro and Titan V2 return HTTP 400.** Each stage records the error in the trace. Chat falls back per model, invalid citations still fail, and the gap is reported rather than hidden.

## Cleanup checklist (after Friday's panel)

1. Export `/var/lib/forecast` results and the needed CloudWatch logs.
2. Empty only this lab's uploads, then delete `forecast-lab-monitoring` and `forecast-lab-host` and confirm `DELETE_COMPLETE`.
3. Remove this lab's archive and test uploads from the data stack bucket, then delete `forecast-lab-data` (and `forecast-lab-ci` if it was created).
4. Save `aws cloudformation describe-stacks` / `list-stacks --stack-status-filter DELETE_COMPLETE` output as cleanup evidence. Leave shared infrastructure untouched.

## AI disclosure

Code and documentation were generated with AI coding assistants (Codex, and Claude Code for the visibility heartbeat, `report.py`, its tests and these documents). The supplied inputs and `check_results.py` are unchanged. Checks run: the full pytest suite, the supplied checker on both CSVs, `report.py --check`, and a negative run showing the heartbeat test fails when the heartbeat is disabled. No secrets or company data were included in prompts.
