# Architecture

One small EC2 host in ap-southeast-2 (stack `forecast-lab-host`) runs two systemd services, the API and the worker. Both use a single SQLite database on encrypted EBS. The host has no inbound ports. The analyst reaches it through an SSM port-forwarding tunnel to `127.0.0.1:8000`.

```mermaid
flowchart LR
    subgraph Browser["Analyst browser (127.0.0.1:8000 via SSM tunnel)"]
        UI["index.html + JS<br/>login, upload, poll with backoff,<br/>chat, review, observability"]
    end

    subgraph EC2["EC2 host · restricted instance role · no inbound ports"]
        API["forecast-api (FastAPI)<br/>sessions · ownership checks<br/>presign · validate · 202 + status URL<br/>chat threads · reviews"]
        W["forecast-worker<br/>1 replica · 8 slots<br/>idempotent commit then ack<br/>visibility heartbeat"]
        DB[("SQLite on EBS<br/>runs, tasks, events, outbox<br/>threads, messages, preferences<br/>reviews (separate from chat)")]
        IDX["Local vector index<br/>current runbook rules only"]
        FB["Labelled fallback chain<br/>chat: external API (Groq) → Qwen 1.5B<br/>embeddings: bge-small ONNX → Potion 2M"]
    end

    S3[("S3 private bucket<br/>uploads/{owner}/{token}.csv<br/>CORS: POST from 127.0.0.1:8000 only")]
    Q["SQS work queue<br/>visibility 60 s"]
    DLQ["SQS dead-letter queue<br/>maxReceive 8"]
    BR["Bedrock<br/>Nova Micro (Converse)<br/>Titan Embed V2"]
    CW["CloudWatch Logs<br/>/forecast-lab/production"]

    UI -- "1 POST /uploads → presigned POST (5 min, ≤1 MB)" --> API
    UI -- "2 direct upload" --> S3
    UI -- "3 POST /runs → 202 {id, status_url}" --> API
    API -- "read back, validate CSV" --> S3
    API -- "one transaction: run + tasks + outbox" --> DB
    W -- "publish outbox (batch ≤10)" --> Q
    Q -- "receive ≤8" --> W
    Q -. "after 8 receives" .-> DLQ
    W -- "commit result, then delete message" --> DB
    UI -- "GET /runs/{id} (owner only)" --> API
    API -- "read-only status tool" --> DB
    API -- "retrieve rules" --> IDX
    API -- "Converse + embeddings" --> BR
    API -. "on SDK error, or USE_BEDROCK=0" .-> FB
    API -- "request spans" --> CW
    W -- "task events" --> CW
```

## Code layout

| Component | Module |
|---|---|
| Entry points (systemd and `start.sh`) | `app.py` (API), `forecast.py` (worker) |
| Settings for local, live and aws profiles | `forecast_app/config.py`, `config/*.env`, `/etc/forecast.env` |
| HTTP routes | `forecast_app/api.py`, with routers in `auth.py`, `runs.py`, `threads.py` and `review.py` |
| Validation and forecast task | `forecast_app/pipeline.py` |
| Worker with 8 slots | `forecast_app/worker.py` |
| S3, SQS outbox and heartbeat | `forecast_app/aws.py` |
| Schema | `forecast_app/storage.py` |
| Traces and cost | `forecast_app/telemetry.py` |
| Chat orchestration | `forecast_app/chat/assistant.py` |
| Model providers (Bedrock, external API, local) | `forecast_app/chat/providers.py` |
| Retrieval | `forecast_app/chat/retrieval.py` |
| Citation and number checks | `forecast_app/chat/guards.py` |
| Prompts v1, v2 and v2-local | `forecast_app/chat/prompts.py` |

## Request lifecycle

1. **Login.** Users A and B are fictional. The server checks the password from `/etc/forecast.env` and issues an opaque session cookie that lasts eight hours. Every route takes the owner from the session, never from the request body.
2. **Upload.** `POST /uploads` signs a five-minute S3 POST for `uploads/{owner}/{token}.csv`, limited to 1 MB. The browser uploads straight to S3. Signed URLs are never logged.
3. **Submit.** `POST /runs?mode=A1&upload=token` reads back the caller's own object and validates it: S#### IDs, 14 consecutive dates, nonnegative integers, at most 1,000 series. It then writes the run, 1,000 tasks and the outbox rows in one SQLite transaction and returns `202` with an opaque ID and status URL. If the same owner submits the same bytes in the same mode, the original run comes back with `duplicate: true`.
4. **Process.** The worker publishes outbox rows to SQS and receives up to eight messages at a time. Before each task it checks the task's durable status: a committed task is acknowledged and logged as `redelivery_ignored`. Results commit before the message is deleted. While a task runs, `forecast_app.aws.heartbeat` resets its visibility to 60 s every 20 s, so a three-minute job stays hidden, and a crashed worker releases it within one period.
5. **Failures.** Temporary errors get three attempts in total (P03). After the third, the task is quarantined as `failed` in SQLite and the run ends `partial` (P07). Messages that cannot be processed redrive to the DLQ after eight receives.
6. **Poll.** The UI polls `GET /runs/{id}` with backoff (400 ms, ×1.5, capped at 3 s) and stops at a terminal state. Status requests time out after 10 seconds. The UI preserves the last progress and retries network errors, timeouts, HTTP 408, 429 and 5xx up to five times. A successful poll resets the retry budget. Other HTTP errors or exhausted retries show a manual Retry status button. The selected run ID is kept in `sessionStorage`, so polling resumes after a refresh. The response shows bytes uploaded separately from tasks completed. `GET /runs/{id}/results.csv` is owner-only and served only once the run is terminal (P11).

## Chat and review

- **Threads.** `POST /threads` generates an opaque ID on the server. SQLite keeps the transcript and active run. Each answer uses up to three recent turns from that run in that thread (400 characters per question and 500 per answer). The previous forecast topic helps classify ambiguous follow-ups. A structured summary covers up to 32 earlier turns for that same run, with up to eight policy IDs and five verified series references. It uses the existing intent labels without another inference call. New status and failure replies contribute topics and series references instead of old counts. Switching back reconstructs the summary from the matching messages. A correction ("Actually I meant A2") replaces the active run. Counts always come from the read-only status tool.
- **Grounding.** Retrieval covers only the current rules in `runbook.csv` (P09 and P10 are retired). Code rejects citations that are unknown, retired or were not retrieved. The model has no tool that writes.
- **Intent.** After ownership checks, a model classifies the message into a fixed set of labels. The server chooses required policies, handles read-only refusals, and validates citations and numbers. A bare run name can resume a question only after an explicit clarification. Invalid classifications cannot change memory.
- **Preference.** "Remember I prefer short replies" saves one preference per owner. `DELETE /preference` removes it and is separate from `DELETE /threads/{id}`.
- **Review.** For A2, the draft holds the run ID, the failed series, one recommendation from a fixed set and the IDs and text of P03/P04. Code checks the draft against the stored result and the current rules. The owner can make one edit, which creates version 2 and must be checked again, then accept or reject a specific version. Review rows live in their own `reviews` table, apart from chat memory. Nothing executes a retry.

## Identity and permissions, kept separate

| Layer | In this sandbox | In production |
| --- | --- | --- |
| User identity | Server sessions for the fictional users A and B | OIDC (Cognito or a corporate IdP) issuing JWTs. The API checks issuer, audience, expiry and signature |
| Authorisation | Owner check on every run, thread, download, preference and review | Same owner checks, plus role claims (analyst, reviewer, ops) mapped to allowed actions |
| AWS permissions | One instance role scoped to `uploads/*` in the stack bucket, the work queue, the two model ARNs and (via `deploy/monitoring.yaml`) append-only logs | Separate task roles: the API can sign, read uploads and send; the worker can receive and delete, with no Bedrock access |

**Shared-role risk.** The API and worker share one instance role. If the API process were compromised, it could also delete queue messages or write results. Isolation would mean ECS Fargate with one task role per service, or at least separate Unix users plus a credential broker on EC2.

## Scaling the eight-slot cap

The cap is enforced in a single process (a thread pool of eight). With several replicas, keep a global cap without a lock service by either:

- setting the queue consumer count × slots per replica ≤ 8 (for example, two replicas × four slots), or
- moving shared state to DynamoDB and holding a conditional-write lease counter (`active < 8`) before each task starts, released at commit.
