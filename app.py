import os
import cloud
import telemetry as obs
import assistant_api
import workflow
from botocore.exceptions import ClientError, BotoCoreError
from fastapi import Header
from starlette.concurrency import run_in_threadpool
import csv
import hashlib
import io
import secrets
import time
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
import forecast as f

app = FastAPI(title="Forecast desk")
f.setup()
app.include_router(workflow.router)
obs.start()
app.middleware("http")(obs.middleware)


@app.get("/")
def home():
    return FileResponse(f.ROOT / "index.html")


@app.post("/login/{user}")
def login(user: str, response: Response, password: str = Header("")):
    if user not in ("A","B"):
        raise HTTPException(400)
    if cloud.enabled and (not password or not secrets.compare_digest(
            password.encode(),os.environ["PASSWORD_"+user].encode())):
        raise HTTPException(401,"Incorrect password")
    token = secrets.token_urlsafe()
    with f.connect() as db:
        db.execute("insert into sessions values(?,?,?)",(token,user,time.time()+28800))
    response.set_cookie("session", token, httponly=True, samesite="strict", max_age=28800)
    return {"owner":user}


def owner(request):
    row = f.connect().execute("select owner from sessions where token=? and expires>?",
                              (request.cookies.get("session"),time.time())).fetchone()
    if not row:
        raise HTTPException(401,"Choose a demo user")
    obs.bind(_owner=row[0])
    return row[0]


@app.get("/runs")
def history(request: Request):
    user = owner(request)
    rows = f.connect().execute("select id,mode from runs where owner=? order by rowid desc",(user,))
    return {"owner":user,"runs":[dict(r) for r in rows]}


@app.post("/runs",status_code=202)
async def submit(request: Request, mode: str="A1"):
    user = owner(request)
    if cloud.enabled:
        token = request.query_params.get("upload","")
        if len(token)!=32 or not token.isalnum():
            raise HTTPException(400,"Missing upload ticket")
        try:
            with obs.stage("s3.read"):
                raw = await run_in_threadpool(cloud.read,user,token)
        except (ClientError,BotoCoreError,ValueError):
            raise HTTPException(422,"Could not verify your uploaded object")
    else:
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw)>1000000:
                raise HTTPException(413,"Upload limit is 1 MB")
    try:
        with obs.stage("validate"):
            groups = f.parse(raw)
    except (ValueError,csv.Error):
        raise HTTPException(422,"Check CSV headers, series IDs, units and 14 consecutive unique days per series.")
    if mode not in ("A1","A2") or (mode=="A2" and set(groups)!={f"S{i:04}" for i in range(1,1001)}):
        raise HTTPException(422,"Use the supplied demand.csv for A2")
    key = user, mode, hashlib.sha256(raw).hexdigest()
    with f.connect() as db:
        db.execute("begin immediate")
        old = db.execute("select id from runs where owner=? and mode=? and digest=?",key).fetchone()
        run = old[0] if old else secrets.token_urlsafe(16)
        if not old:
            db.execute("insert into runs values(?,?,?,?)",(run,*key))
            with obs.stage("enqueue",tasks=len(groups)):
                f.enqueue(db,run,groups,mode)
                db.execute("insert into run_origins values(?,?)",(run,obs.current.get()["request_id"]))
        obs.bind(run=run,duplicate=bool(old))
    return {"id":run,"status_url":"/runs/"+run,"duplicate":bool(old)}


@app.get("/runs/{run}")
def status(run: str, request: Request):
    db = f.connect()
    row = db.execute("select mode from runs where id=? and owner=?",(run,owner(request))).fetchone()
    if not row:
        raise HTTPException(404)
    obs.bind(run=run)
    counts = dict.fromkeys(["pending","running","success","failed"],0)
    counts.update(dict(db.execute("select status,count(*) from tasks where run=? group by status",(run,))))
    state = "processing" if counts["pending"]+counts["running"] else (
        "partial" if counts["failed"] and counts["success"] else "failed" if counts["failed"] else "complete")
    errors = db.execute("select sid,attempts,error from tasks where run=? and status='failed'",(run,))
    return dict(mode=row[0],status=state,total=sum(counts.values()),errors=[dict(e) for e in errors],**counts)


@app.get("/runs/{run}/{kind}.csv")
def download(run: str, kind: str, request: Request):
    info = status(run,request)
    if info["status"]=="processing":
        raise HTTPException(409)
    if kind=="results":
        query="select sid as series_id,status,forecast from tasks where run=? order by sid"
    elif kind=="events":
        # Commit order (rowid) is the true serialization order; wall-clock ts can step after sleep or NTP.
        query="select sid as series_id,attempt,event,ts from events where run=? order by rowid"
    else:
        raise HTTPException(404)
    rows = f.connect().execute(query,(run,))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([c[0] for c in rows.description])
    writer.writerows(rows)
    name = info["mode"] + ("-events" if kind=="events" else "")
    return Response(out.getvalue(), media_type="text/csv",headers={"Content-Disposition":f"attachment; filename={name}.csv"})


@app.get("/config")
def config():
    return {"aws":cloud.enabled,"chat":os.getenv("ENABLE_CHAT")=="1"}


@app.post("/uploads")
def upload(request: Request):
    user = owner(request)
    if not cloud.enabled:
        raise HTTPException(404)
    token = secrets.token_hex(16)
    try:
        return {"token":token,**cloud.ticket(user,token)}
    except (BotoCoreError,ClientError):
        raise HTTPException(503,"Upload service unavailable")


@app.post("/runs/{run}/chat")
def chat(run: str, request: Request, body: dict):
    user=owner(request)
    if not f.connect().execute("select 1 from runs where id=? and owner=?",(run,user)).fetchone():
        raise HTTPException(404)
    with f.connect() as db:
        db.execute("begin immediate")
        item=db.execute("select tid from compatibility where owner=? and run=?",(user,run)).fetchone()
        if item:
            tid=item[0]
        else:
            tid=secrets.token_urlsafe(18)
            db.execute("insert into threads(id,owner,active,created) values(?,?,?,?)",(tid,user,run,time.time()))
            db.execute("insert into compatibility values(?,?,?)",(user,run,tid))
    return workflow.message(tid,request,dict(body,run=run))


@app.get("/runs/{run}/observability")
def observability(run: str, request: Request, response: Response):
    user=owner(request)
    if not f.connect().execute("select 1 from runs where id=? and owner=?",(run,user)).fetchone():
        raise HTTPException(404)
    response.headers["Cache-Control"]="no-store"
    return obs.report(user,run)
