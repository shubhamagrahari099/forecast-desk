"""Owner-scoped traces. Only explicit metadata fields enter the trace store."""
import json
import os
import logging
import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal

import forecast as f
import cloud

current = ContextVar("request_trace", default=None)
GROUP = "/forecast-lab/production"
rates = {"input":"0.037", "output":"0.148", "embedding":"0.026004"} # Sydney USD/million
models = {"input":"amazon.nova-micro-v1:0","embedding":"amazon.titan-embed-text-v2:0"}


def setup():
    with f.connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS traces(id TEXT PRIMARY KEY, owner TEXT, run TEXT,
            payload TEXT NOT NULL, sent INTEGER DEFAULT 0);
        CREATE INDEX IF NOT EXISTS trace_owner ON traces(owner,run);
        CREATE TABLE IF NOT EXISTS stream_state(stream TEXT PRIMARY KEY, cursor INTEGER);
        CREATE TABLE IF NOT EXISTS run_origins(run TEXT PRIMARY KEY, request_id TEXT);
        """)


def bind(**fields):
    trace = current.get()
    if trace is not None:
        trace.update(fields)


@contextmanager
def stage(name, **fields):
    start = time.perf_counter()
    trace = current.get()
    span = dict(stage=name, outcome="ok", **fields)
    if trace is not None:
        span["offset_ms"] = round((start-trace["_start"])*1000,2)
        trace["stages"].append(span)
    try:
        yield span
    except Exception as exc:
        span["outcome"] = "error"
        span["error"] = getattr(exc,"response",{}).get("Error",{}).get("Code",type(exc).__name__)
        raise
    finally:
        span["ms"] = round((time.perf_counter()-start)*1000,2)


def usage(kind, n, model, local=False):
    t=current.get()
    if t is None:
        return
    if not isinstance(n,int) or n<0:
        t["incomplete"]=True
        return
    # local=True: on-host models; local="api": external API. Neither is priced at Bedrock rates.
    key=(local+"_" if isinstance(local,str) else "local_" if local else "")+kind
    t["tokens"][key]=t["tokens"].get(key,0)+n
    if local:
        if isinstance(local,str):
            t["external_model"]=model
        return
    expected=models["embedding" if kind=="embedding" else "input"]
    override=os.getenv("USD_PER_MILLION_"+kind.upper())
    if override is None and (model!=expected or os.getenv("AWS_DEFAULT_REGION")!="ap-southeast-2"):
        t["incomplete"]=True
        return
    rate=Decimal(override or rates[kind])
    t["rates"][kind]=str(rate)
    t["usd"]=float(Decimal(str(t["usd"]))+rate*n/1000000)


def record(t,route,code):
    t.update(route=route,http=code,ms=round((time.perf_counter()-t.pop("_start"))*1000,2))
    owner=t.pop("_owner",None)
    with f.connect() as db:
        db.execute("insert into traces(id,owner,run,payload) values(?,?,?,?)",
                   (t["request_id"],owner,t.get("run"),json.dumps(t)))


async def middleware(request,call_next):
    if request.url.path.endswith("/observability") or request.url.path in ("/","/config"):
        return await call_next(request)
    t=dict(request_id=secrets.token_hex(16),ts=time.time(),_start=time.perf_counter(),
           stages=[],tokens={},usd=0,rates={},incomplete=False)
    token=current.set(t)
    code=500
    try:
        response=await call_next(request)
        code=response.status_code
        response.headers["X-Request-ID"]=t["request_id"]
        return response
    finally:
        route=getattr(request.scope.get("route"),"path","unmatched")
        current.reset(token)
        try:
            from starlette.concurrency import run_in_threadpool
            await run_in_threadpool(record,t,route,code)
        except Exception:
            logging.exception("Trace persistence failed")


def report(user,run):
    db=f.connect()
    rows=db.execute("""select payload,sent from traces where owner=? and run=?
                       order by rowid desc limit 200""",(user,run))
    recent=[dict(json.loads(row[0]),exported=bool(row[1])) for row in rows]
    events=db.execute("select event from events where run=? order by ts,rowid",(run,))
    active=peak=retries=duplicates=0
    for (event,) in events:
        active+=int(event=="start")-int(event in ("success","quarantined","retry"))
        peak=max(peak,active)
        retries+=event=="retry"
        duplicates+=event=="redelivery_ignored"
    origin=db.execute("select request_id from run_origins where run=?",(run,)).fetchone()
    return dict(traces=recent,peak=peak,retries=retries,duplicates=duplicates,
                origin=origin[0] if origin else None,cloudwatch=os.getenv("CW_EXPORT")=="1")


def flush(logs):
    db=f.connect()
    for stream in ("api","worker"):
        if stream=="api":
            rows=db.execute("select rowid,payload from traces where sent=0 order by rowid limit 60").fetchall()
        else:
            rows=db.execute("""select e.rowid,e.run,e.sid,e.attempt,e.event,e.ts,r.request_id
               from events e left join run_origins r on e.run=r.run
               where e.rowid>coalesce((select cursor from stream_state where stream='worker'),0)
               order by e.rowid limit 500""").fetchall()
        if not rows:
            continue
        now=int(time.time()*1000)
        batch=[]
        for r in rows:
            msg=r["payload"] if stream=="api" else json.dumps(dict(r))
            batch.append(dict(timestamp=now,message=msg))
        result=logs.put_log_events(logGroupName=GROUP,logStreamName=stream,logEvents=batch)
        if result.get("rejectedLogEventsInfo"):
            raise RuntimeError("CloudWatch rejected batch")
        with db:
            if stream=="api":
                db.executemany("update traces set sent=1 where rowid=?",[(r[0],) for r in rows])
            else:
                db.execute("insert or replace into stream_state values('worker',?)",(rows[-1][0],))


def export_loop():
    while True:
        try:
            flush(cloud.client("logs"))
        except Exception as exc:
            logging.warning("CloudWatch delivery pending: %s",type(exc).__name__)
            time.sleep(20)
        time.sleep(4)


def start():
    setup()
    if os.getenv("CW_EXPORT")=="1":
        threading.Thread(target=export_loop,daemon=True).start()
