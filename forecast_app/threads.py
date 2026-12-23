"""Owner-bound chat threads: opaque IDs, bounded memory, one saved preference, deletion.

Memory per thread = a bounded summary of topics, policy IDs and series references + the three latest turns for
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
from .chat import assistant, guards, intent, memory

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
RUN_ID = re.compile(r"(?<![\w-])[A-Za-z0-9_-]{22}(?![\w-])")
ALIAS = re.compile(r"\bA[12]\b")
# A message that only names a run ("A1", "for A1 please"), typically the answer to "Which run?".
BARE_RUN = re.compile(r"(?:(?:for|about|run|the|it'?s|use|in|with)\s+)*(?:A[12]|[A-Za-z0-9_-]{22})"
                      r"(?:\s+run)?(?:\s+please)?[.?!]*", re.I)


def pending_question(db, tid, question):
    """If the last turn asked which run and this message only names one, answer the original question."""
    if not BARE_RUN.fullmatch(question):
        return question
    last = db.execute("select question,reply from messages where thread=? order by seq desc limit 1",
                      (tid,)).fetchone()
    if last and json.loads(last["reply"]).get("needs_run") and not BARE_RUN.fullmatch(last["question"]):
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
    target = resolve(db, user, q, body.get("run"), row["active"])
    if not config.chat_enabled():
        raise HTTPException(503, "Chat is disabled")
    question = pending_question(db, tid, q) if target else q
    try:
        kind, brief = intent.classify(question, previous=memory.previous_topic(db, tid, target))
    except (BotoCoreError, ClientError, ValueError, KeyError, TypeError, IndexError):
        raise HTTPException(503, "Could not interpret the message. Please try again.")
    if kind == "save_short" and BARE_RUN.fullmatch(q):
        kind = "status"
    save = kind == "save_short"
    short = bool(pref or save or brief)

    def simple(text):
        return dict(answer=text, sources={})

    if save:
        reply = simple("Saved your preference for short replies.")
    elif kind == "style_only":
        reply = simple("No preference changed. You can ask me to remember short replies.")
    elif kind == "write":
        reply = simple(guards.READ_ONLY_REPLY)
    elif kind == "financial":
        reply = simple(guards.REVENUE_REPLY)
    elif kind == "read_style":
        reply = simple("You prefer short replies." if pref else "No saved preference. Please provide a run or preference.")
    elif kind == "retry" and not target:
        try:
            reply = assistant.retry_policy()
        except ValueError:
            raise HTTPException(503, "Could not verify the retry policy.")
    elif not target:
        reply = simple("Which run?" if short else "Which forecast run do you mean? Please provide its ID.")
        reply["needs_run"] = True
    else:
        reply = answer(db, tid, row, request, target, question, short, kind)
    if kind in ("save_short", "read_style", "style_only"):
        reply["topic"] = "style"
    elif target and kind in memory.TOPICS:
        reply["topic"] = kind
    reply.update(run=target, style="short" if short else "standard")
    reply.setdefault("prompt", PROMPT)
    store(db, user, tid, row, q, reply, target, save)
    return reply


def answer(db, tid, row, request, target, question, short, kind):
    obs.bind(run=target, prompt=PROMPT)
    history = memory.recent(db, tid, target)
    summary = row["summary"]
    if row["active"] != target:
        summary = memory.compact(db, tid, target) if row["revision"] > memory.RECENT else ""
    try:
        with obs.stage("tool.status") as span:
            info = runs.status(target, request)      # module lookup, so tests can inject a timeout
            span.update(state=info["status"], success=info["success"], failed=info["failed"])
        context = dict(intent=kind, recent=history, summary=summary, short=short)
        reply = assistant.ask(target, question, info, context=context)
        mentioned = set(memory.SERIES.findall(question + " " + reply["answer"]))
        series = [e["sid"] for e in info["errors"] if e["sid"] in mentioned]
        if series:
            reply["series"] = series[:5]
        return reply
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
        summary = memory.compact(db, tid, target) if target and seq > memory.RECENT else ""
        db.execute("update threads set active=?,summary=?,revision=? where id=?", (target, summary, seq, tid))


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
