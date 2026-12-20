"""Owner-bound dialogue and versioned human review. No queue write access."""
import csv
import json
import os
import re
import secrets
import time
from fastapi import APIRouter, HTTPException, Request
from botocore.exceptions import BotoCoreError, ClientError

import assistant_api as ai
import forecast as f
import telemetry as obs

router = APIRouter()
PROMPT = "v2"
ACTIONS = (
    "Retain the failure for manual review.",
    "Escalate the exhausted failure to the operations team for manual review.",
    "Document the upstream error and hold the failure for manual review.",
)


def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS threads(
        id TEXT PRIMARY KEY, owner TEXT, active TEXT, summary TEXT DEFAULT '',
        revision INTEGER DEFAULT 0, created REAL);
    CREATE TABLE IF NOT EXISTS messages(
        thread TEXT, seq INTEGER, question TEXT, reply TEXT, run TEXT, PRIMARY KEY(thread,seq));
    CREATE TABLE IF NOT EXISTS preferences(owner TEXT PRIMARY KEY, style TEXT);
    CREATE TABLE IF NOT EXISTS reviews(
        id TEXT, version INTEGER, owner TEXT, run TEXT, payload TEXT,
        reviewer TEXT, decision TEXT, decided REAL, PRIMARY KEY(id,version));
    """)
    # Migrate prior per-run chats once so normal thread deletion also covers them.
    db.execute("begin immediate")
    for user,run in db.execute("select distinct owner,run from turns").fetchall():
        tid=secrets.token_urlsafe(18)
        old=db.execute("select question,answer from turns where owner=? and run=? order by rowid",(user,run)).fetchall()
        db.execute("insert into threads values(?,?,?,?,?,?)",(tid,user,run,"",len(old),time.time()))
        for seq,(q,a) in enumerate(old,1):
            db.execute("insert into messages values(?,?,?,?,?)",(tid,seq,q,json.dumps(dict(answer=a,sources={})),run))
    db.execute("delete from turns")
    db.execute("create table if not exists compatibility(owner text,run text,tid text,primary key(owner,run))")


def owned(db,user,thread):
    row=db.execute("select * from threads where owner=? and id=?",(user,thread)).fetchone()
    if not row:
        raise HTTPException(404,"Conversation unavailable")
    return row


def resolve(db,user,question,selected,active):
    # Never infer access from a client-supplied ID. Resolve aliases only if unambiguous.
    found=re.findall(r"(?<![\w-])[A-Za-z0-9_-]{22}(?![\w-])",question)
    aliases=re.findall(r"\bA[12]\b",question.upper())
    if len(set(found+aliases))>1:
        return None
    if aliases:
        rows=db.execute("select id from runs where owner=? and mode=?",(user,aliases[0])).fetchall()
        if not rows:
            raise HTTPException(404,"Run unavailable")
        if len(rows)!=1:
            return None
        return rows[0][0]
    target=found[0] if found else selected or active
    if target and (not isinstance(target,str) or not db.execute(
            "select 1 from runs where owner=? and id=?",(user,target)).fetchone()):
        raise HTTPException(404,"Run unavailable")
    return target


@router.get("/threads")
def threads(request: Request):
    from app import owner
    user=owner(request)
    db=f.connect()
    pref=db.execute("select style from preferences where owner=?",(user,)).fetchone()
    rows=db.execute("select id,active,created from threads where owner=? order by created desc",(user,))
    return {"threads":[dict(r) for r in rows],"style":pref[0] if pref else None}


@router.post("/threads",status_code=201)
def create(request: Request):
    from app import owner
    user=owner(request)
    tid=secrets.token_urlsafe(18)
    with f.connect() as db:
        db.execute("insert into threads(id,owner,created) values(?,?,?)",(tid,user,time.time()))
    return {"id":tid}


@router.get("/threads/{tid}")
def read(tid:str,request: Request):
    from app import owner
    db=f.connect()
    row=owned(db,owner(request),tid)
    rows=db.execute("select question,reply,run from messages where thread=? order by seq",(tid,))
    return {"active":row["active"],"summary":row["summary"],
            "messages":[dict(question=q,reply=json.loads(a),run=r) for q,a,r in rows]}


@router.delete("/threads/{tid}")
def delete(tid:str,request: Request):
    from app import owner
    user=owner(request)
    with f.connect() as db:
        db.execute("begin immediate")
        owned(db,user,tid)
        db.execute("delete from compatibility where tid=?",(tid,))
        db.execute("delete from messages where thread=?",(tid,))
        db.execute("delete from threads where id=?",(tid,))
    return {"deleted":True}


@router.delete("/preference")
def forget(request: Request):
    from app import owner
    with f.connect() as db:
        db.execute("delete from preferences where owner=?",(owner(request),))
    return {"deleted":True}


@router.post("/threads/{tid}/messages")
def message(tid:str,request:Request,body:dict):
    from app import owner, config, status
    user=owner(request)
    db=f.connect()
    row=owned(db,user,tid)
    q=body.get("question")
    if not isinstance(q,str) or not 1<=len(q.strip())<=1000:
        raise HTTPException(422,"Enter a question up to 1000 characters")
    q=q.strip()
    pref=db.execute("select style from preferences where owner=?",(user,)).fetchone()
    save=bool(re.fullmatch(r"remember (?:that )?i prefer short replies[.!]?",q,re.I))
    target=resolve(db,user,q,body.get("run"),row["active"])
    short=bool(pref or save)
    def simple(text):
        return dict(answer=text,sources={})
    if save:
        reply=simple("Saved your preference for short replies.")
    elif re.search("preference",q,re.I):
        reply=simple("You prefer short replies." if pref else "No saved preference. Please provide a run or preference.")
    elif not target:
        reply=simple("Which run?" if short else "Which forecast run do you mean? Please provide its ID.")
    else:
        obs.bind(run=target,prompt=PROMPT)
        if not config()["chat"]:
            raise HTTPException(503,"Chat is disabled")
        recent=db.execute("""select question,reply from messages where thread=? and run=?
            order by seq desc limit 3""",(tid,target)).fetchall()
        history=[dict(question=r[0],answer=json.loads(r[1])["answer"]) for r in reversed(recent)]
        try:
            with obs.stage("tool.status") as span:
                info=status(target,request)
                span.update(state=info["status"],success=info["success"],failed=info["failed"])
            context=dict(recent=history,summary=row["summary"] if row["active"]==target else "",
                         short=short)
            reply=ai.ask(user,target,q,info,context=context)
        except TimeoutError:
            raise HTTPException(503,"Status lookup timed out. Please try again.")
        except (BotoCoreError,ClientError,ValueError,KeyError,TypeError,IndexError):
            raise HTTPException(503,"Could not verify the answer. Please try again.")
    reply.update(run=target,style="short" if short else "standard")
    reply.setdefault("prompt",PROMPT)
    seq=row["revision"]+1
    with db:
        db.execute("begin immediate")
        latest=owned(db,user,tid)
        if latest["revision"]!=row["revision"]:
            raise HTTPException(409,"Conversation changed. Refresh and try again.")
        if save:
            db.execute("insert or replace into preferences values(?,?)",(user,"short"))
        db.execute("insert into messages values(?,?,?,?,?)",(tid,seq,q,json.dumps(reply),target))
        summary=row["summary"] if row["active"]==target else ""
        if seq>3 and target:
            # Summarize topics and verified policy IDs only. Never cache stale counts.
            summary=compact(db,tid,target,seq-3)
        db.execute("update threads set active=?,summary=?,revision=? where id=?",(target,summary,seq,tid))
    return reply


def facts(db,user,run):
    row=db.execute("select mode from runs where owner=? and id=?",(user,run)).fetchone()
    if not row:
        raise HTTPException(404,"Run unavailable")
    failures=[dict(r) for r in db.execute("""select sid,attempts,error from tasks
        where run=? and status='failed' order by sid""",(run,))]
    pending=db.execute("select 1 from tasks where run=? and status in ('pending','running')",(run,)).fetchone()
    if row[0]!="A2" or pending or not failures or any(r["attempts"]!=3 for r in failures):
        raise HTTPException(409,"Requires a completed A2 run with exhausted failures")
    with (f.DATA/"runbook.csv").open() as file:
        policies={r["id"]:r["rule"] for r in csv.DictReader(file)
                  if r["status"]=="current" and r["id"] in ("P03","P04")}
    if set(policies)!={"P03","P04"}:
        raise HTTPException(409,"Required policies unavailable")
    return dict(run=run,failures=failures,policies=policies)


def validate(db,user,run,draft):
    if draft.get("recommendation") not in ACTIONS or any(
        draft.get(k)!=v for k,v in facts(db,user,run).items()):
        raise HTTPException(422,"Unsupported recommendation or stale evidence")


def store(db,user,run,key,version,draft):
    validate(db,user,run,draft)
    draft.update(timestamp=time.time(),editor=user if version>1 else None)
    db.execute("insert into reviews(id,version,owner,run,payload) values(?,?,?,?,?)",
               (key,version,user,run,json.dumps(draft)))
    return dict(id=key,version=version,**draft)


@router.get("/runs/{run}/reviews")
def reviews(run:str,request:Request):
    from app import owner
    user=owner(request)
    db=f.connect()
    if not db.execute("select 1 from runs where id=? and owner=?",(run,user)).fetchone():
        raise HTTPException(404)
    rows=db.execute("""select id,version,payload,reviewer,decision,decided from reviews
                       where run=? and owner=? order by rowid desc""",(run,user))
    return dict(actions=ACTIONS,history=[dict(id=i,version=v,reviewer=u,decision=d,decided=t,
                                            **json.loads(p)) for i,v,p,u,d,t in rows])


@router.post("/runs/{run}/reviews",status_code=201)
def draft(run:str,request:Request):
    from app import owner,config
    user=owner(request)
    db=f.connect()
    evidence=facts(db,user,run)
    if not config()["chat"]:
        raise HTTPException(503,"Chat is disabled")
    obs.bind(run=run,prompt="review-v1")
    try:
        choice,model=ai.recommend(evidence,ACTIONS)
    except (BotoCoreError,ClientError,ValueError,KeyError,TypeError,IndexError):
        raise HTTPException(503,"Draft could not be verified")
    with db:
        db.execute("begin immediate")
        return store(db,user,run,secrets.token_urlsafe(16),1,
                     dict(**evidence,recommendation=choice,model=model,prompt="review-v1"))


@router.post("/reviews/{key}")
def review(key:str,request:Request,body:dict):
    from app import owner
    user=owner(request)
    with f.connect() as db:
        db.execute("begin immediate")
        row=db.execute("select * from reviews where owner=? and id=? order by version desc limit 1",
                       (user,key)).fetchone()
        if not row:
            raise HTTPException(404)
        v=row["version"]
        if type(body.get("version")) is not int or body["version"]!=v:
            raise HTTPException(409,"Refresh the review before deciding")
        payload=json.loads(row["payload"])
        run=row["run"]
        obs.bind(run=run,review_id=key,version=v)
        action=body.get("action")
        if action=="edit" and v==1 and set(body)=={"version","action","recommendation"}:
            if body["recommendation"]==payload["recommendation"]:
                raise HTTPException(422,"Choose a different recommendation")
            payload["recommendation"]=body["recommendation"]
            return store(db,user,run,key,2,payload)
        if action not in ("accept","reject") or set(body)!={"version","action"} or row["decision"]:
            raise HTTPException(409,"Invalid or already decided review")
        if action=="accept":
            validate(db,user,run,payload)
        db.execute("update reviews set decision=?,reviewer=?,decided=? where id=? and version=?",
                   (action,user,time.time(),key,v))
        return dict(decision=action,version=v)


def compact(db,tid,target,last):
    """Bound the summary to policy references for this run. Counts always come from the tool."""
    older=db.execute("""select reply from messages where thread=? and seq<=? and run=?
                        order by seq desc limit 10""",(tid,last,target))
    ids=sorted({k for r in older for k in json.loads(r[0])["sources"]})
    summary=f"Active forecast {target}. Previous policies: {', '.join(ids) or 'none'}. Refresh status."
    db.execute("update threads set summary=? where id=?",(summary,tid))
    return summary
