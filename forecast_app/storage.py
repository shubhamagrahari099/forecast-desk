"""SQLite: one file shared by the API and worker processes (WAL mode).

Forecast state, the transactional outbox, chat threads, the review trail and request traces all
live here. Review rows are a separate table from chat memory, so deleting a thread never touches
the audit trail.
"""
import json
import secrets
import sqlite3
import time

from . import config

SCHEMA = """
pragma journal_mode=wal;
-- Forecasting
create table if not exists sessions(token text primary key, owner text, expires real);
create table if not exists runs(id text primary key, owner text, mode text, digest text,
    unique(owner,mode,digest));
create table if not exists tasks(run text, sid text, observations text, attempts integer default 0,
    status text default 'pending', forecast text, error text, primary key(run,sid));
create table if not exists queue(run text, sid text);            -- outbox / local queue
create table if not exists events(run text, sid text, attempt integer, event text, ts real);
create index if not exists timeline on events(run,ts);
-- Chat memory (owner-bound) and the separate human-review trail
create table if not exists turns(owner text, run text, question text, answer text);  -- legacy
create table if not exists threads(id text primary key, owner text, active text,
    summary text default '', revision integer default 0, created real);
create table if not exists messages(thread text, seq integer, question text, reply text, run text,
    primary key(thread,seq));
create index if not exists messages_by_run on messages(thread,run,seq);
create table if not exists preferences(owner text primary key, style text);
create table if not exists compatibility(owner text, run text, tid text, primary key(owner,run));
create table if not exists reviews(id text, version integer, owner text, run text, payload text,
    reviewer text, decision text, decided real, primary key(id,version));
-- Observability
create table if not exists traces(id text primary key, owner text, run text,
    payload text not null, sent integer default 0);
create index if not exists trace_owner on traces(owner,run);
create table if not exists stream_state(stream text primary key, cursor integer);
create table if not exists run_origins(run text primary key, request_id text);
"""

# SQLite is a database stored in a local file.

# It stores information such as:
# - User sessions
# - Forecast runs
# - Tasks
# - Forecast results
# - Processing events
# - Chat conversations
# - Human reviews
# - Request traces


def connect():
    db = sqlite3.connect(config.db_path(), timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("pragma synchronous=normal")
    return db


def setup():
    with connect() as db:
        db.executescript(SCHEMA)
        migrate_turns(db)


def migrate_turns(db):
    """Move pre-thread per-run chats into threads once, so thread deletion also covers them."""
    db.execute("begin immediate")
    for user, run in db.execute("select distinct owner,run from turns").fetchall():
        tid = secrets.token_urlsafe(18)
        old = db.execute("select question,answer from turns where owner=? and run=? order by rowid",
                         (user, run)).fetchall()
        db.execute("insert into threads values(?,?,?,?,?,?)", (tid, user, run, "", len(old), time.time()))
        for seq, (q, a) in enumerate(old, 1):
            db.execute("insert into messages values(?,?,?,?,?)",
                       (tid, seq, q, json.dumps(dict(answer=a, sources={})), run))
    db.execute("delete from turns")
