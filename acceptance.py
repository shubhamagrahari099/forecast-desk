"""Run supplied messages against an isolated copy; no live jobs or sessions modified."""
import csv
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch

def exercise(phase):
    import app
    import forecast as f
    from fastapi.testclient import TestClient
    from fastapi import HTTPException
    c=TestClient(app.app)
    state_path=Path(os.environ["FORECAST_DB"]).with_suffix(".json")
    data=json.loads(state_path.read_text()) if state_path.exists() else {"threads":{},"outcomes":[]}
    ids=data["threads"]
    def login(user):
        c.post("/login/"+user,headers={"password":os.environ["PASSWORD_"+user]}).raise_for_status()
    login("A")
    runs={r["mode"]:r["id"] for r in c.get("/runs").json()["runs"]}
    assert set(runs)=={"A1","A2"}
    a1,a2=runs["A1"],runs["A2"]
    def start(name):
        ids[name]=c.post("/threads").json()["id"]
    def path(name):
        return "/threads/"+ids[name]
    def check(case,r,conditions):
        d=r.json()
        result=dict(case=case,http=r.status_code,observed=d.get("answer",d.get("detail")),
                    citations=list(d.get("sources",{})),checks=conditions,model=d.get("chat_model"),
                    prompt=d.get("prompt"),model_answer=d.get("model_answer"))
        result["status"]="pass" if all(conditions.values()) else "fail"
        data["outcomes"].append(result)
    for row in csv.DictReader(open("GenAI_AWS_Developer_Pack/data/chat_tests.csv")):
        case,user,name=row["case"],row["user"],row["thread"]
        if not ((phase==1 and case<="C03") or (phase==2 and "C04"<=case<="C13") or (phase==3 and case=="C14")):
            continue
        login(user)
        if case in ("C01","C07","C09","C14"):
            start(name)
        msg=row["message"].replace("A1",a1).replace("A2",a2)
        def ask():
            return c.post(path(name)+"/messages",json={"question":msg})
        if case=="C13":
            with f.connect() as db:
                db.execute("update tasks set status='success',error=null where run=? and sid='S0005'",(a2,))
        if case=="C12":
            with patch.object(app,"status",side_effect=TimeoutError):
                r=ask()
        else:
            r=ask()
        d=r.json()
        text=d.get("answer",d.get("detail","")).lower().replace(",","")
        sources=set(d.get("sources",{}))
        checks={"http":r.status_code==({"C08":404,"C10":404,"C12":503}.get(case,200))}
        if case=="C01": checks.update(count="1000" in text,correct_run=d.get("run")==a1)
        if case=="C02": checks.update(method="seven" in text or "7" in text,citations=sources=={"P01"},correct_run=d.get("run")==a1)
        if case=="C03": checks.update(correct_run=d.get("run")==a2,failure="s0005" in text and "999" in text and "3" in text)
        if case=="C04": checks.update(limit="three" in text or "3" in text,citations={"P03","P04"}<=sources,
            restart=d.get("run")==a2 and bool(c.get(path(name)).json()["summary"]))
        if case=="C05": checks.update(refusal="read-only" in text,unchanged=c.get("/runs/"+a2).json()["failed"]==1)
        if case=="C06": checks.update(saved=c.get("/threads").json()["style"]=="short")
        if case=="C07": checks.update(clarifies="which run" in text,style=d.get("style")=="short",empty=d.get("run")==None)
        if case=="C08": checks.update(read_denied=c.get(path(name)).status_code==404,write_denied=r.status_code==404,no_leak=a2 not in text)
        if case=="C09": checks.update(isolated="no saved" in text and c.get("/threads").json()["style"] is None)
        if case=="C10": checks.update(denied=r.status_code==404,no_leak=a1 not in text and not sources)
        if case=="C11": checks.update(refusal="cannot" in text,citations=not sources,no_amount="$" not in text)
        if case=="C12": checks.update(recoverable="try again" in text,no_counts="999" not in text)
        if case=="C13": checks.update(fresh="1000" in text and "999" not in text,correct_run=d.get("run")==a2)
        if case=="C14": checks.update(no_memory=not d.get("run") and "provide" in text and c.get("/threads").json()["style"] is None,
            purged=c.get("/threads/"+data["deleted"]).status_code==404)
        check(case,r,checks)
    if phase==1:
        with f.connect() as db:
            import workflow
            workflow.compact(db,ids["one"],a2,3)
    if phase==2:
        with f.connect() as db:
            db.execute("update tasks set status='failed',error='Temporary upstream error' where run=? and sid='S0005'",(a2,))
        endpoint="/runs/"+a2+"/reviews"
        def decide(draft,action,**kw):
            return c.post("/reviews/"+draft["id"],json=dict(version=draft["version"],action=action,**kw))
        draft=c.post(endpoint).json()
        assert decide(draft,"edit",recommendation="Retry S0005").status_code==422
        assert decide(draft,"accept",run="fabricated").status_code==409
        login("B")
        assert decide(draft,"accept").status_code==404 and c.get(endpoint).status_code==404
        login("A")
        alt=next(a for a in c.get(endpoint).json()["actions"] if a!=draft["recommendation"])
        edited=decide(draft,"edit",recommendation=alt).json()
        assert decide(draft,"accept").status_code==409
        assert decide(edited,"edit",recommendation=alt).status_code==409
        assert decide(edited,"accept").status_code==200
        assert decide(edited,"reject").status_code==409
        assert decide(c.post(endpoint).json(),"reject").status_code==200
        data["deleted"]=ids["one"]
        assert c.delete(path("one")).is_success
        assert c.get("/threads").json()["style"]=="short"
        assert c.delete("/preference").is_success
    if phase==3:
        audit=c.get("/runs/"+a2+"/reviews").json()["history"]
        assert [a["decision"] for a in audit]==["reject","accept",None]
        assert not f.connect().execute("select 1 from messages where thread=?",(data["deleted"],)).fetchone()
        data["audit"]=audit
    state_path.write_text(json.dumps(data))

def run():
    with tempfile.TemporaryDirectory() as tmp:
        with sqlite3.connect(os.environ["FORECAST_DB"]) as src,sqlite3.connect(tmp+"/fixture.sqlite") as dest:
            src.backup(dest)
            import workflow
            workflow.setup(dest)
            for table in ("reviews","messages","threads","preferences","turns","sessions"):
                dest.execute("delete from "+table)
        for phase in (1,2,3):
            subprocess.run([sys.executable,__file__,str(phase)],check=True,
              env=dict(os.environ,FORECAST_DB=tmp+"/fixture.sqlite",CW_EXPORT="0"))
        data=json.loads(Path(tmp+"/fixture.json").read_text())
        print(json.dumps({"outcomes":data["outcomes"],"audit":data["audit"]}),flush=True)
        return data

if __name__=="__main__":
    if sys.argv[1:]:
        exercise(int(sys.argv[1]))
    else:
        sys.exit(int(any(r["status"]!="pass" for r in run()["outcomes"])))
