from conftest import upload
from forecast_app import review, storage
from forecast_app.chat import assistant, intent


def test_conversation_and_review(aws,monkeypatch):
    c=aws
    t=upload(c)
    run=c.post("/runs?mode=A2&upload="+t).json()["id"]
    with storage.connect() as db:
        db.execute("update tasks set status='success' where run=?",(run,))
        db.execute("update tasks set status='failed', attempts=3 where run=? and sid='S0005'",(run,))
    tid=c.post("/threads").json()["id"]
    path="/threads/"+tid
    def ask(q):
        return c.post(path+"/messages",json={"question":q})
    labels = iter(["status", "save_short", "write", "write"])
    monkeypatch.setattr(intent, "classify", lambda q, **kw: (next(labels), False))
    assert ask("How did it finish?").json()["run"] is None
    assert ask("Remember I prefer short replies.").json()["style"]=="short"
    assert ask("Rerun "+run).json()["run"]==run
    assert ask("Cancel now").is_success
    assert c.get(path).json()["summary"]
    assert ask("Look up "+"a"*22).status_code==404
    monkeypatch.setattr(assistant,"recommend",lambda facts,actions:(actions[0],"stub"))
    url="/runs/"+run+"/reviews"
    d=c.post(url).json()
    endpoint="/reviews/"+d["id"]
    def decide(version,action,**kw):
        return c.post(endpoint,json=dict(action=action,version=version,**kw))
    assert decide(1,"edit",recommendation="retry all").status_code==422
    assert decide(1,"accept",ids=["P99"]).status_code==409
    assert decide(1,"edit",recommendation=review.ACTIONS[1]).is_success
    assert decide(1,"accept").status_code==409
    with storage.connect() as db:
        db.execute("update tasks set attempts=1 where sid='S0005'")
    assert decide(2,"accept").status_code==409
    with storage.connect() as db:
        db.execute("update tasks set attempts=3 where sid='S0005'")
    assert decide(2,"accept").is_success
    assert decide(2,"reject").status_code==409
    c.post("/login/B",headers={"password":"beta"})
    assert c.get(path).status_code==ask("hello").status_code==c.delete(path).status_code==404
    assert c.get(url).status_code==decide(2,"accept").status_code==404
    assert c.get("/threads").json()["style"] is None
    c.post("/login/A",headers={"password":"alpha"})
    assert c.delete(path).is_success
    assert c.get("/threads").json()["style"]=="short"
    assert c.delete("/preference").is_success
    assert c.get(url).json()["history"][0]["decision"]=="accept"
