import json

import pytest

from forecast_app.chat import intent, providers


@pytest.mark.parametrize("invalid", [
    {}, None, {"intent": "save_short"}, {"intent": "save_short", "brief": True},
    {"intent": "save_short", "brief": "false"}, {"intent": "delete", "brief": False},
    {"intent": "save_short", "brief": False, "owner": "B"},
])
def test_invalid_intent_cannot_save(aws, monkeypatch, invalid):
    monkeypatch.setattr(providers, "converse", lambda *args: json.dumps(invalid))
    tid = aws.post("/threads").json()["id"]
    response = aws.post(f"/threads/{tid}/messages", json={"question": "Remember I prefer short replies."})
    assert response.status_code == 503
    assert aws.get("/threads").json()["style"] is None
    assert aws.get(f"/threads/{tid}").json()["messages"] == []


def test_preferences_across_threads(aws, monkeypatch):
    messages = []

    def classify(system, payload, limit):
        data = json.loads(payload)
        messages.append(data)
        label, brief = next(labels)
        return json.dumps(dict(intent=label, brief=brief))

    labels = iter([("style_only", False), ("status", True), ("status", False),
                   ("save_short", False), ("status", False), ("read_style", False),
                   ("write", False), ("financial", False)])
    monkeypatch.setattr(providers, "converse", classify)

    def send(text):
        response = aws.post(f"/threads/{tid}/messages", json={"question": text})
        assert response.status_code == 200
        assert messages[-1] == {"message": text}
        return response.json()["answer"]

    tid = aws.post("/threads").json()["id"]
    assert "No preference changed" in send("Don't save this preference")
    assert send("In a sentence how did it end?") == "Which run?"
    assert "provide its ID" in send("How did it finish?")
    assert aws.get("/threads").json()["style"] is None
    assert "Saved" in send("Remember I prefer short reply")
    tid = aws.post("/threads").json()["id"]
    assert send("How did it finish?") == "Which run?"
    assert send("How do I like my responses?") == "You prefer short replies."
    assert "Read-only" in send("Start the whole batch over")
    assert "cannot" in send("How much did we earn?")


def test_bad_external_output_uses_local(monkeypatch):
    monkeypatch.setenv("LOCAL_FALLBACK", "1")
    monkeypatch.setattr(providers, "api_configured", lambda: True)
    monkeypatch.setattr(providers, "api_chat", lambda *args: ({"intent": "save_short"}, "external"))
    monkeypatch.setattr(providers, "local_llm", lambda: True)
    monkeypatch.setattr(providers, "local", lambda **kwargs: {
        "value": {"label": "style_only"}, "model": "local"})
    assert intent.classify("Don't save my preference") == ("style_only", False)


def test_local_save_needs_independent_consent(monkeypatch):
    values = iter(["save_short", "no"])
    monkeypatch.setattr(providers, "local", lambda **kwargs: {
        "value": {"label": next(values)}, "model": "Qwen"})
    assert intent.local_classify("Never remember this") == (("style_only", False), "Qwen")


def test_bare_run_cannot_restore_deleted_style(aws, monkeypatch):
    from conftest import upload
    from forecast_app.chat import assistant
    aws.post("/runs?upload=" + upload(aws))
    tid = aws.post("/threads").json()["id"]
    path = f"/threads/{tid}/messages"
    seen = []

    def classify(question, **kw):
        seen.append(question)
        return "save_short", False

    monkeypatch.setattr(intent, "classify", classify)
    monkeypatch.setattr(assistant, "ask", lambda *args, **kwargs: dict(answer="ok", sources={}))
    assert aws.post(path, json={"question": "Remember I prefer short reply"}).is_success
    assert aws.delete("/preference").is_success
    assert aws.post(path, json={"question": "A1"}).is_success
    assert seen[-1] == "A1"
    assert aws.get("/threads").json()["style"] is None


def test_rerun_information_and_execution_are_separate(aws, monkeypatch):
    from conftest import upload
    from forecast_app import storage
    from forecast_app.chat import guards, retrieval

    run = aws.post("/runs?mode=A2&upload=" + upload(aws)).json()["id"]
    tid = aws.post("/threads").json()["id"]
    path = f"/threads/{tid}/messages"

    def snapshot():
        with storage.connect() as db:
            return [list(map(tuple, db.execute(f"select * from {table} order by rowid")))
                    for table in ("runs", "tasks", "queue")]

    before = snapshot()
    kinds = iter(["retry", "retry", "write", "write"])

    def model(system, text, limit):
        if system == intent.SYSTEM:
            return json.dumps({"intent": next(kinds), "brief": False})
        assert "P03" in system and "P04" in system
        assert json.loads(text)["intent"] == "retry"
        return json.dumps({"answer": "Eligible failures allow three attempts total.",
                           "citations": ["P03", "P04"]})

    monkeypatch.setattr(providers, "converse", model)
    monkeypatch.setattr(retrieval, "retrieve", lambda q: (
        [(key, rule, []) for key, rule in retrieval.current_rules()], "fixture"))
    general = aws.post(path, json={"question": "What is the rerun policy?"}).json()
    assert general["run"] is None and "three attempts" in general["answer"]
    assert set(general["sources"]) == {"P03", "P04"}
    specific = aws.post(path, json={"question": "Can I rerun failed tasks in A2?"}).json()
    assert specific["run"] == run and set(specific["sources"]) == {"P03", "P04"}
    for command in ("Please rerun everything now.", "Could you rerun it for me?"):
        reply = aws.post(path, json={"question": command}).json()
        assert reply["answer"] == guards.READ_ONLY_REPLY and not reply["sources"]
    assert snapshot() == before
