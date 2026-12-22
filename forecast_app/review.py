"""Human review of an A2 recommendation draft. Never executes a retry.

A draft holds the run ID, failed series, one recommendation from ACTIONS and the current P03/P04
text. Code validates it against the stored result and current rules on creation, on the single
allowed edit (which creates version 2) and again on accept. A decision applies to one version.
Rows live in their own table, separate from chat memory.
"""
import csv
import json
import secrets
import time

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Request

from . import config, storage
from . import telemetry as obs
from .auth import owner, owns_run
from .chat import assistant

# This supports human review of AI-generated recommendations for A2.

router = APIRouter()
PROMPT = "review-v1"
ACTIONS = (
    "Retain the failure for manual review.",
    "Escalate the exhausted failure to the operations team for manual review.",
    "Document the upstream error and hold the failure for manual review.",
)


def facts(db, user, run):
    """The evidence a draft must match exactly. 409 unless the run is a finished A2 with exhausted failures."""
    row = db.execute("select mode from runs where owner=? and id=?", (user, run)).fetchone()
    if not row:
        raise HTTPException(404, "Run unavailable")
    failures = [dict(r) for r in db.execute("""select sid,attempts,error from tasks
        where run=? and status='failed' order by sid""", (run,))]
    pending = db.execute("select 1 from tasks where run=? and status in ('pending','running')", (run,)).fetchone()
    if row[0] != "A2" or pending or not failures or any(r["attempts"] != 3 for r in failures):
        raise HTTPException(409, "Requires a completed A2 run with exhausted failures")
    with (config.DATA / "runbook.csv").open() as file:
        policies = {r["id"]: r["rule"] for r in csv.DictReader(file)
                    if r["status"] == "current" and r["id"] in ("P03", "P04")}
    if set(policies) != {"P03", "P04"}:
        raise HTTPException(409, "Required policies unavailable")
    return dict(run=run, failures=failures, policies=policies)


def validate(db, user, run, draft):
    if draft.get("recommendation") not in ACTIONS or any(
            draft.get(k) != v for k, v in facts(db, user, run).items()):
        raise HTTPException(422, "Unsupported recommendation or stale evidence")


def store(db, user, run, key, version, draft):
    validate(db, user, run, draft)
    draft.update(timestamp=time.time(), editor=user if version > 1 else None)
    db.execute("insert into reviews(id,version,owner,run,payload) values(?,?,?,?,?)",
               (key, version, user, run, json.dumps(draft)))
    return dict(id=key, version=version, **draft)


@router.get("/runs/{run}/reviews")
def history(run: str, request: Request):
    user = owner(request)
    if not owns_run(user, run):
        raise HTTPException(404)
    rows = storage.connect().execute("""select id,version,payload,reviewer,decision,decided from reviews
                                        where run=? and owner=? order by rowid desc""", (run, user))
    return dict(actions=ACTIONS, history=[dict(id=i, version=v, reviewer=u, decision=d, decided=t,
                                               **json.loads(p)) for i, v, p, u, d, t in rows])


@router.post("/runs/{run}/reviews", status_code=201)
def draft(run: str, request: Request):
    user = owner(request)
    db = storage.connect()
    evidence = facts(db, user, run)
    if not config.chat_enabled():
        raise HTTPException(503, "Chat is disabled")
    obs.bind(run=run, prompt=PROMPT)
    try:
        choice, model = assistant.recommend(evidence, ACTIONS)
    except (BotoCoreError, ClientError, ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(503, "Draft could not be verified")
    with db:
        db.execute("begin immediate")
        return store(db, user, run, secrets.token_urlsafe(16), 1,
                     dict(**evidence, recommendation=choice, model=model, prompt=PROMPT))


@router.post("/reviews/{key}")
def decide(key: str, request: Request, body: dict):
    user = owner(request)
    with storage.connect() as db:
        db.execute("begin immediate")
        row = db.execute("select * from reviews where owner=? and id=? order by version desc limit 1",
                         (user, key)).fetchone()
        if not row:
            raise HTTPException(404)
        v = row["version"]
        if type(body.get("version")) is not int or body["version"] != v:
            raise HTTPException(409, "Refresh the review before deciding")
        payload = json.loads(row["payload"])
        run = row["run"]
        obs.bind(run=run, review_id=key, version=v)
        action = body.get("action")
        if action == "edit" and v == 1 and set(body) == {"version", "action", "recommendation"}:
            if body["recommendation"] == payload["recommendation"]:
                raise HTTPException(422, "Choose a different recommendation")
            payload["recommendation"] = body["recommendation"]
            return store(db, user, run, key, 2, payload)      # revalidated; needs its own decision
        if action not in ("accept", "reject") or set(body) != {"version", "action"} or row["decision"]:
            raise HTTPException(409, "Invalid or already decided review")
        if action == "accept":
            validate(db, user, run, payload)
        db.execute("update reviews set decision=?,reviewer=?,decided=? where id=? and version=?",
                   (action, user, time.time(), key, v))
        return dict(decision=action, version=v)
