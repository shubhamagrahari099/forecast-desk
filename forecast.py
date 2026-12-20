import os
import cloud
import csv
import io
import json
import re
import sqlite3
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "GenAI_AWS_Developer_Pack/data"
DB = Path(os.environ["FORECAST_DB"]) if cloud.enabled else ROOT / "local.sqlite"
FAULTS = json.loads((DATA / "faults.json").read_text())
SLOTS = 8


def connect():
    db = sqlite3.connect(DB, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("pragma synchronous=normal")
    return db


def setup():
    import workflow
    with connect() as db:
        db.executescript("""
        pragma journal_mode=wal;
        create table if not exists turns(owner text,run text,question text,answer text);
        create table if not exists sessions(token text primary key, owner text, expires real);
        create table if not exists runs(id text primary key, owner text, mode text, digest text,
            unique(owner,mode,digest));
        create table if not exists tasks(run text, sid text, observations text, attempts integer default 0,
            status text default 'pending', forecast text, error text, primary key(run,sid));
        create table if not exists queue(run text,sid text);
        create table if not exists events(run text,sid text,attempt integer,event text,ts real);
        create index if not exists timeline on events(run,ts);
        """)
        workflow.setup(db)


def parse(raw):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    if next(reader, None) != ["series_id","date","units"]:
        raise ValueError
    groups = defaultdict(dict)
    for sid, day, units in reader:
        d = date.fromisoformat(day)
        if (not re.fullmatch(r"S[0-9]{4}", sid) or d in groups[sid]
                or not re.fullmatch(r"[0-9]{1,10}", units)):
            raise ValueError
        groups[sid][d] = int(units)
    if not groups or len(groups) > 1000:
        raise ValueError
    for days in groups.values():
        if len(days) != 14 or (max(days)-min(days)).days != 13:
            raise ValueError
    return {s: [days[d] for d in sorted(days)[-7:]] for s, days in groups.items()}


def enqueue(db, run, groups, mode):
    db.executemany("insert into tasks(run,sid,observations) values(?,?,?)",
                   [(run,s,json.dumps(v)) for s,v in groups.items()])
    ids = list(groups)
    if mode == "A2":
        ids += FAULTS["duplicate_deliveries"]
    db.executemany("insert into queue values(?,?)", [(run,s) for s in ids])


def process(item, delay):
    qid, run, sid, mode = item
    db = connect()
    def event(name):
        db.execute("insert into events values(?,?,?,?,?)", (run,sid,n,name,time.time()))

    def acknowledge():
        db.execute("delete from queue where rowid=?", (qid,))

    with db:
        db.execute("begin immediate")
        status, n, values = db.execute(
            "select status,attempts,observations from tasks where run=? and sid=?",
            (run,sid)).fetchone()
        if status in ("success","failed"):
            event("redelivery_ignored")
            acknowledge()
            return True
        if status == "running":
            return
        n += 1
        db.execute("update tasks set status='running',attempts=? where run=? and sid=?", (n,run,sid))
        event("start")

    time.sleep(delay)
    faults = FAULTS if mode == "A2" else defaultdict(list)
    failure = (sid in faults["transient_fail_all_attempts"] or
               (n == 1 and sid in faults["transient_fail_first_attempt"]))
    state = ("failed" if n >= 3 else "pending") if failure else "success"
    result = None if failure else f"{sum(json.loads(values))/7:.2f}"
    crash = sid in faults["crash_after_commit_before_ack_once"]
    with db:
        db.execute("update tasks set status=?,forecast=?,error=? where run=? and sid=?",
                   (state,result,"Temporary upstream error" if failure else None,run,sid))
        event({"pending":"retry","failed":"quarantined","success":"success"}[state])
        if crash:
            event("simulated_crash_before_ack")
        elif state != "pending":
            acknowledge()
    return not crash and state != "pending"
    # Unacknowledged rows are delivered again. Terminal tasks cannot be rewritten.


def drain(delay=0.06, continuous=False):
    import fcntl
    with open(str(DB)+".lock","a") as lock, ThreadPoolExecutor(SLOTS) as pool:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = connect()
        with db:
            db.execute("update tasks set status='pending',attempts=attempts-1 where status='running'")
        if cloud.enabled:
            return cloud.worker(db,pool,process,SLOTS,delay)
        while True:
            batch = db.execute("""select q.rowid,q.run,q.sid,r.mode from queue q
                join runs r on r.id=q.run order by q.rowid limit ?""",(SLOTS,)).fetchall()
            if not batch:
                if not continuous:
                    return
                time.sleep(.25)
            for job in [pool.submit(process,item,delay) for item in batch]:
                job.result()


if __name__ == "__main__":
    setup()
    drain(continuous=True)
