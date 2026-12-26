"""Bounded, run-specific conversation context. No additional model call or separate cache."""
import json
import re

RECENT = 3
OLDER = 32
TOPICS = {
    "method": "forecast calculation",
    "retry": "retry limits and eligibility",
    "failure": "failed series",
    "status": "run progress and results",
    "write": "read-only restriction",
    "financial": "unsupported financial question",
}
SERIES = re.compile(r"\bS\d{4}\b")


def turns(db, tid, run, limit, offset=0):
    rows = db.execute("""select question,reply from messages where thread=? and run=?
                         order by seq desc limit ? offset ?""", (tid, run, limit, offset))
    for question, reply in rows:
        yield question, json.loads(reply)


def previous_topic(db, tid, run):
    """Only forecast topics may inform a follow-up. Never carry forward an instruction."""
    if run:
        for _, reply in turns(db, tid, run, RECENT):
            kind = reply.get("topic")
            if kind in ("method", "retry", "status", "failure"):
                return kind
    return None


def recent(db, tid, run):
    history = []
    for question, reply in turns(db, tid, run, RECENT):
        kind = reply.get("topic")
        if reply.get("topic") == "style":
            continue
        # The transcript retains original answers. Do not reinsert stale status values into prompts.
        answer = reply["answer"]
        if kind in ("failure", "status"):
            answer = "Previously discussed " + TOPICS[kind] + ". Use fresh status."
            if reply.get("series"):
                answer += " Earlier references: " + ", ".join(reply["series"])
        history.append(dict(question=question[:400], answer=answer[:500]))
    return history[::-1]


def compact(db, tid, run, *, recent=RECENT):
    """Summarize topics in order of last mention, excluding exactly the recent turns of this run."""
    topics, policies, series = {}, {}, {}
    for _, reply in turns(db, tid, run, OLDER, recent):
        kind = reply.get("topic")
        if kind in TOPICS:
            topics[kind] = TOPICS[kind]
        for key in reply.get("sources", {}):
            if re.fullmatch(r"P\d{2}", key):
                policies[key] = None
        for sid in reply.get("series", []):
            if SERIES.fullmatch(sid):
                series[sid] = None
    parts = [f"Active forecast {run}."]
    if topics:
        parts.append("Earlier topics: " + ", ".join(reversed(topics.values())) + ".")
    if policies:
        parts.append("Previous policies: " + ", ".join(list(policies)[:8]) + ".")
    if series:
        parts.append("Previously discussed series: " + ", ".join(list(series)[:5]) + ".")
    parts.append("Use current status and retrieved rules for facts.")
    return " ".join(parts)
