import json

from conftest import upload
from forecast_app import storage
from forecast_app.chat import assistant, intent, memory


def test_followup_after_switch_and_restart(aws, monkeypatch):
    runs = {mode: aws.post(f"/runs?mode={mode}&upload=" + upload(aws)).json()["id"]
            for mode in ("A1", "A2")}
    with storage.connect() as db:
        db.execute("update tasks set status='success' where run=?", (runs["A2"],))
        db.execute("update tasks set status='failed',attempts=3 where run=? and sid='S0005'", (runs["A2"],))
    path = "/threads/" + aws.post("/threads").json()["id"]
    topics, calls = [], []
    kinds = iter(["failure", "method", "retry", "retry", "status", "status", "method", "status"])

    def classify(question, previous=None):
        topics.append(previous)
        return next(kinds), False

    def ask(target, question, info, context):
        calls.append((target, info, context))
        ids = {"method": ["P01"], "retry": ["P03", "P04"]}.get(context["intent"], [])
        answer = "999 successful. S0005 failed." if info["failed"] else "Current result"
        return dict(answer=answer, sources=dict.fromkeys(ids, "rule"))

    monkeypatch.setattr(intent, "classify", classify)
    monkeypatch.setattr(assistant, "ask", ask)

    def send(q):
        assert aws.post(path+"/messages", json={"question": q}).is_success

    send("What failed on A2?")
    send("How was A1 calculated?")
    assert topics[-1] is None and not calls[-1][2]["recent"]
    send("Can A2 failures be retried?")
    assert topics[-1] == "failure"
    assert "999" not in str(calls[-1][2]["recent"])
    send("Does that limit apply here?")
    assert topics[-1] == "retry"
    send("How is it going?")
    send("Is it finished?")
    summary = aws.get(path).json()["summary"]
    assert all(x in summary for x in ["failed series", "S0005", "P03", "P04"])
    assert all(x not in summary for x in ["999", "P01", runs["A1"]])
    send("How was A1 calculated?")
    assert "S0005" not in str(calls[-1][2])
    storage.setup()
    with storage.connect() as db:
        db.execute("update tasks set status='success' where run=?", (runs["A2"],))
    send("What about A2 now?")
    target, info, context = calls[-1]
    assert target == runs["A2"] and info["success"] == 1000
    assert context["summary"] == summary
    assert [t["question"] for t in context["recent"]] == [
        "Does that limit apply here?", "How is it going?", "Is it finished?"]
    assert aws.delete(path).is_success
    assert "S0005" not in memory.compact(storage.connect(), path.split("/")[-1], target)


def test_bounded_prompt_and_no_window_overlap(local_client):
    with storage.connect() as db:
        for seq in range(45):
            reply = dict(answer="a"*1000, sources={"P01": "rule"} if seq >= 42 else {},
                         topic="method" if seq >= 42 else "status", series=[f"S{seq:04d}"])
            db.execute("insert into messages values(?,?,?,?,?)", ("t", seq, "q"*1000, json.dumps(reply), "r"))
        history = memory.recent(db, "t", "r")
        summary = memory.compact(db, "t", "r")
    assert len(history) == 3 and all(len(t["question"]) <= 400 and len(t["answer"]) <= 500 for t in history)
    assert "P01" not in summary and "calculation" not in summary
    assert "S0041" in summary and "S0042" not in summary and summary.count("S00") == 5


def test_previous_topic_cannot_authorize_preference(monkeypatch):
    labels = iter(["save_short", "style_only"])
    prompts = []

    def choose(question, system, choices, examples=None):
        prompts.append(system)
        return next(labels), "local"

    monkeypatch.setattr(intent, "local_choice", choose)
    result, _ = intent.local_classify("I like brief answers", previous="status")
    assert result == ("style_only", False)
    assert "Previous discussion" in prompts[0] and prompts[1] == intent.LOCAL_SYSTEM
