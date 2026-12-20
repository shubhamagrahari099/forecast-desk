"""Forecast tasks: validate the upload, queue one task per series, process each idempotently."""
import csv
import io
import json
import re
import time
from collections import defaultdict
from datetime import date
from functools import lru_cache

from . import config, storage

DAYS = 14
WINDOW = 7


@lru_cache(maxsize=1)
def faults():
    """Test-only fault plan, applied to A2 runs."""
    return json.loads((config.DATA / "faults.json").read_text())


def parse(raw):
    """Return {series_id: latest 7 values}. Raises ValueError on any invalid input (P02, P06)."""
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    if next(reader, None) != ["series_id", "date", "units"]:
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
        if len(days) != DAYS or (max(days) - min(days)).days != DAYS - 1:
            raise ValueError
    return {s: [days[d] for d in sorted(days)[-WINDOW:]] for s, days in groups.items()}


def enqueue(db, run, groups, mode):
    db.executemany("insert into tasks(run,sid,observations) values(?,?,?)",
                   [(run, s, json.dumps(v)) for s, v in groups.items()])
    ids = list(groups)
    if mode == "A2":
        ids += faults()["duplicate_deliveries"]
    db.executemany("insert into queue values(?,?)", [(run, s) for s in ids])


def process(item, delay):
    """Run one delivery. Returns True when the message may be acknowledged.

    The task row is the source of truth: a committed task is acknowledged without running again,
    so duplicate deliveries and redelivery after a crash cannot overwrite a result or count twice.
    The result commits before the acknowledgement (commit, then ack)."""
    qid, run, sid, mode = item
    db = storage.connect()

    def event(name):
        db.execute("insert into events values(?,?,?,?,?)", (run, sid, n, name, time.time()))

    def acknowledge():
        db.execute("delete from queue where rowid=?", (qid,))

    with db:
        db.execute("begin immediate")
        status, n, values = db.execute(
            "select status,attempts,observations from tasks where run=? and sid=?", (run, sid)).fetchone()
        if status in ("success", "failed"):
            event("redelivery_ignored")
            acknowledge()
            return True
        if status == "running":
            return None
        n += 1
        db.execute("update tasks set status='running',attempts=? where run=? and sid=?", (n, run, sid))
        event("start")

    time.sleep(delay)
    plan = faults() if mode == "A2" else defaultdict(list)
    failure = (sid in plan["transient_fail_all_attempts"] or
               (n == 1 and sid in plan["transient_fail_first_attempt"]))
    state = ("failed" if n >= 3 else "pending") if failure else "success"     # P03: three attempts
    result = None if failure else f"{sum(json.loads(values)) / WINDOW:.2f}"     # P01: 7-day mean
    crash = sid in plan["crash_after_commit_before_ack_once"]
    with db:
        db.execute("update tasks set status=?,forecast=?,error=? where run=? and sid=?",
                   (state, result, "Temporary upstream error" if failure else None, run, sid))
        event({"pending": "retry", "failed": "quarantined", "success": "success"}[state])
        if crash:
            event("simulated_crash_before_ack")     # row stays queued: redelivered once, then ignored
        elif state != "pending":
            acknowledge()
    return not crash and state != "pending"
