"""Forecast runs: upload, submit (202 + status URL), status, owner-only downloads, observability."""
import csv
import hashlib
import io
import secrets

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from . import aws, config, pipeline, storage
from . import telemetry as obs
from .auth import owner, owns_run


# A run means one execution of a forecast job.

# This file manages:
# - File uploads
# - Forecast submission
# - Run history
# - Progress tracking
# - Result downloads
# - Run ownership
# - Execution information


router = APIRouter()
EXPECTED_SERIES = {f"S{i:04}" for i in range(1, 1001)}


@router.get("/runs")
def history(request: Request):
    user = owner(request)
    rows = storage.connect().execute("select id,mode from runs where owner=? order by rowid desc", (user,))
    return {"owner": user, "runs": [dict(r) for r in rows]}


@router.post("/uploads")
def upload(request: Request):
    """aws mode: a five-minute presigned POST for one owner-scoped key. Local mode posts the body."""
    user = owner(request)
    if not config.aws():
        raise HTTPException(404)
    token = secrets.token_hex(16)
    try:
        return {"token": token, **aws.ticket(user, token)}
    except (BotoCoreError, ClientError):
        raise HTTPException(503, "Upload service unavailable")


async def read_upload(request, user):
    if config.aws():
        token = request.query_params.get("upload", "")
        if len(token) != 32 or not token.isalnum():
            raise HTTPException(400, "Missing upload ticket")
        try:
            with obs.stage("s3.read"):
                return await run_in_threadpool(aws.read, user, token)
        except (ClientError, BotoCoreError, ValueError):
            raise HTTPException(422, "Could not verify your uploaded object")
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > config.UPLOAD_LIMIT:
            raise HTTPException(413, "Upload limit is 1 MB")
    return bytes(raw)


@router.post("/runs", status_code=202)
async def submit(request: Request, mode: str = "A1"):
    user = owner(request)
    raw = await read_upload(request, user)
    try:
        with obs.stage("validate"):
            groups = pipeline.parse(raw)
    except (ValueError, csv.Error):
        raise HTTPException(422, "Check CSV headers, series IDs, units and 14 consecutive unique days per series.")
    if mode not in ("A1", "A2") or (mode == "A2" and set(groups) != EXPECTED_SERIES):
        raise HTTPException(422, "Use the supplied demand.csv for A2")
    # Same owner, mode and bytes: return the original run instead of creating a duplicate.
    key = user, mode, hashlib.sha256(raw).hexdigest()
    with storage.connect() as db:
        db.execute("begin immediate")
        old = db.execute("select id from runs where owner=? and mode=? and digest=?", key).fetchone()
        run = old[0] if old else secrets.token_urlsafe(16)
        if not old:   # run, tasks and outbox rows commit together
            db.execute("insert into runs values(?,?,?,?)", (run, *key))
            with obs.stage("enqueue", tasks=len(groups)):
                pipeline.enqueue(db, run, groups, mode)
                db.execute("insert into run_origins values(?,?)", (run, obs.current.get()["request_id"]))
        obs.bind(run=run, duplicate=bool(old))
    return {"id": run, "status_url": "/runs/" + run, "duplicate": bool(old)}


@router.get("/runs/{run}")
def status(run: str, request: Request):
    """Read-only status, also used as the chat assistant's status tool."""
    db = storage.connect()
    row = db.execute("select mode from runs where id=? and owner=?", (run, owner(request))).fetchone()
    if not row:
        raise HTTPException(404)
    obs.bind(run=run)
    counts = dict.fromkeys(["pending", "running", "success", "failed"], 0)
    counts.update(dict(db.execute("select status,count(*) from tasks where run=? group by status", (run,))))
    state = "processing" if counts["pending"] + counts["running"] else (
        "partial" if counts["failed"] and counts["success"] else "failed" if counts["failed"] else "complete")
    errors = db.execute("select sid,attempts,error from tasks where run=? and status='failed'", (run,))
    return dict(mode=row[0], status=state, total=sum(counts.values()), errors=[dict(e) for e in errors], **counts)


@router.get("/runs/{run}/{kind}.csv")
def download(run: str, kind: str, request: Request):
    info = status(run, request)
    if info["status"] == "processing":
        raise HTTPException(409)   # P11: download after a terminal state
    if kind == "results":
        query = "select sid as series_id,status,forecast from tasks where run=? order by sid"
    elif kind == "events":
        # Commit order (rowid) is the true serialization order; wall-clock ts can step after sleep or NTP.
        query = "select sid as series_id,attempt,event,ts from events where run=? order by rowid"
    else:
        raise HTTPException(404)
    rows = storage.connect().execute(query, (run,))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([c[0] for c in rows.description])
    writer.writerows(rows)
    name = info["mode"] + ("-events" if kind == "events" else "")
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}.csv"})


@router.get("/runs/{run}/observability")
def observability(run: str, request: Request, response: Response):
    user = owner(request)
    if not owns_run(user, run):
        raise HTTPException(404)
    response.headers["Cache-Control"] = "no-store"
    return obs.report(user, run)
