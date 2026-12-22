"""Owner-bound chat threads: opaque IDs, bounded memory, one saved preference, deletion.

Memory per thread = a bounded summary (policy IDs only, never counts) + the three latest turns for
the active run. A correction ("Actually I meant A2") replaces the active run. Counts always come
from the read-only status tool. No route here can write to runs, tasks or the queue.
"""
import json
import re
import secrets
import time

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, HTTPException, Request

from . import config, runs, storage
from . import telemetry as obs
from .auth import owner, owns_run
from .chat import assistant

# This manages multiple chatbot conversations.

# It handles:
# - Creating conversations
# - Saving messages
# - Loading previous messages
# - Deleting conversations
# - Remembering limited context
# - Saving preferences
# - Separating users' conversations


router = APIRouter()
PROMPT = "v2"
SAVE_PREFERENCE = re.compile(r"remember (?:that )?i prefer short replies[.!]?", re.I)
RUN_ID = re.compile(r"(?<![\w-])[A-Za-z0-9_-]{22}(?![\w-])")
ALIAS = re.compile(r"\bA[12]\b")
# A message that only names a run ("A1", "for A1 please"), typically the answer to "Which run?".
BARE_RUN = re.compile(r"(?:(?:for|about|run|the|it'?s|use|in|with)\s+)*(?:A[12]|[A-Za-z0-9_-]{22})"
                      r"(?:\s+run)?(?:\s+please)?[.?!]*", re.I)


def pending_question(db, tid, question):
    """If the last turn asked which run and this message only names one, answer the original question."""
    if not BARE_RUN.fullmatch(question):
        return question
    last = db.execute("select question,run from messages where thread=? order by seq desc limit 1",
                      (tid,)).fetchone()
    if last and last["run"] is None and not BARE_RUN.fullmatch(last["question"]):
        return f"{last['question']} ({question})"
    return question


def owned(db, user, thread):
    row = db.execute("select * from threads where owner=? and id=?", (user, thread)).fetchone()
    if not row:
        raise HTTPException(404, "Conversation unavailable")   # same answer whether absent or not yours
    return row


def resolve(db, user, question, selected, active):
    """Which run the question is about. None means ask for clarification.

    Never infer access from a client-supplied ID: every candidate is checked against the owner."""
    found = RUN_ID.findall(question)
    aliases = ALIAS.findall(question.upper())
    if len(set(found + aliases)) > 1:
        return None
    if aliases:
        rows = db.execute("select id from runs where owner=? and mode=?", (user, aliases[0])).fetchall()
        if not rows:
            raise HTTPException(404, "Run unavailable")
        return rows[0][0] if len(rows) == 1 else None
    target = found[0] if found else selected or active
    if target and (not isinstance(target, str) or not owns_run(user, target)):
        raise HTTPException(404, "Run unavailable")
    return target


@router.get("/threads")
def list_threads(request: Request):
    user = owner(request)
    db = storage.connect()
    pref = db.execute("select style from preferences where owner=?", (user,)).fetchone()
    rows = db.execute("select id,active,created from threads where owner=? order by created desc", (user,))
    return {"threads": [dict(r) for r in rows], "style": pref[0] if pref else None}


@router.post("/threads", status_code=201)
def create(request: Request):
    user = owner(request)
    tid = secrets.token_urlsafe(18)
    with storage.connect() as db:
        db.execute("insert into threads(id,owner,created) values(?,?,?)", (tid, user, time.time()))
    return {"id": tid}


@router.get("/threads/{tid}")
def read(tid: str, request: Request):
    db = storage.connect()
    row = owned(db, owner(request), tid)
    rows = db.execute("select question,reply,run from messages where thread=? order by seq", (tid,))
    return {"active": row["active"], "summary": row["summary"],
            "messages": [dict(question=q, reply=json.loads(a), run=r) for q, a, r in rows]}


@router.delete("/threads/{tid}")
def delete(tid: str, request: Request):
    """Removes the thread, its messages, summary and alias record. Reviews are kept (audit trail)."""
    user = owner(request)
    with storage.connect() as db:
        db.execute("begin immediate")
        owned(db, user, tid)
        db.execute("delete from compatibility where tid=?", (tid,))
        db.execute("delete from messages where thread=?", (tid,))
        db.execute("delete from threads where id=?", (tid,))
    return {"deleted": True}


@router.delete("/preference")
def forget(request: Request):
    """Separate operation from thread deletion, as the brief requires."""
    with storage.connect() as db:
        db.execute("delete from preferences where owner=?", (owner(request),))
    return {"deleted": True}


@router.post("/threads/{tid}/messages")
def message(tid: str, request: Request, body: dict):
    user = owner(request)
    db = storage.connect()
    row = owned(db, user, tid)
    q = body.get("question")
    if not isinstance(q, str) or not 1 <= len(q.strip()) <= 1000:
        raise HTTPException(422, "Enter a question up to 1000 characters")
    q = q.strip()
    pref = db.execute("select style from preferences where owner=?", (user,)).fetchone()
    save = bool(SAVE_PREFERENCE.fullmatch(q))
    target = resolve(db, user, q, body.get("run"), row["active"])
    short = bool(pref or save)

    def simple(text):
        return dict(answer=text, sources={})

    if save:
        reply = simple("Saved your preference for short replies.")
    elif re.search("preference", q, re.I):
        reply = simple("You prefer short replies." if pref else "No saved preference. Please provide a run or preference.")
    elif not target:
        reply = simple("Which run?" if short else "Which forecast run do you mean? Please provide its ID.")
    else:
        reply = answer(db, tid, row, request, target, pending_question(db, tid, q), short)
    reply.update(run=target, style="short" if short else "standard")
    reply.setdefault("prompt", PROMPT)
    store(db, user, tid, row, q, reply, target, save)
    return reply


def answer(db, tid, row, request, target, question, short):
    obs.bind(run=target, prompt=PROMPT)
    if not config.chat_enabled():
        raise HTTPException(503, "Chat is disabled")
    recent = db.execute("""select question,reply from messages where thread=? and run=?
        order by seq desc limit 3""", (tid, target)).fetchall()
    history = [dict(question=r[0], answer=json.loads(r[1])["answer"]) for r in reversed(recent)]
    try:
        with obs.stage("tool.status") as span:
            info = runs.status(target, request)      # module lookup, so tests can inject a timeout
            span.update(state=info["status"], success=info["success"], failed=info["failed"])
        context = dict(recent=history, summary=row["summary"] if row["active"] == target else "", short=short)
        return assistant.ask(target, question, info, context=context)
    except TimeoutError:
        raise HTTPException(503, "Status lookup timed out. Please try again.")
    except (BotoCoreError, ClientError, ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(503, "Could not verify the answer. Please try again.")


def store(db, user, tid, row, question, reply, target, save):
    seq = row["revision"] + 1
    with db:
        db.execute("begin immediate")
        if owned(db, user, tid)["revision"] != row["revision"]:
            raise HTTPException(409, "Conversation changed. Refresh and try again.")
        if save:
            db.execute("insert or replace into preferences values(?,?)", (user, "short"))
        db.execute("insert into messages values(?,?,?,?,?)", (tid, seq, question, json.dumps(reply), target))
        summary = row["summary"] if row["active"] == target else ""
        if seq > 3 and target:
            summary = compact(db, tid, target, seq - 3)
        db.execute("update threads set active=?,summary=?,revision=? where id=?", (target, summary, seq, tid))


def compact(db, tid, target, last):
    """Bound the summary to policy references for this run. Counts always come from the tool."""
    older = db.execute("""select reply from messages where thread=? and seq<=? and run=?
                          order by seq desc limit 10""", (tid, last, target))
    ids = sorted({k for r in older for k in json.loads(r[0])["sources"]})
    summary = f"Active forecast {target}. Previous policies: {', '.join(ids) or 'none'}. Refresh status."
    db.execute("update threads set summary=? where id=?", (summary, tid))
    return summary


@router.post("/runs/{run}/chat")
def run_chat(run: str, request: Request, body: dict):
    """Legacy per-run chat: one thread per (owner, run), kept for the dashboard's run panel."""
    user = owner(request)
    if not owns_run(user, run):
        raise HTTPException(404)
    with storage.connect() as db:
        db.execute("begin immediate")
        item = db.execute("select tid from compatibility where owner=? and run=?", (user, run)).fetchone()
        if item:
            tid = item[0]
        else:
            tid = secrets.token_urlsafe(18)
            db.execute("insert into threads(id,owner,active,created) values(?,?,?,?)", (tid, user, run, time.time()))
            db.execute("insert into compatibility values(?,?,?)", (user, run, tid))
    return message(tid, request, dict(body, run=run))
