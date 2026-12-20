"""End-to-end API trace check, without returning prompts, responses or credentials."""
import os
import requests

base="http://127.0.0.1:8000"
s=requests.Session()
s.post(base+"/login/A",headers={"password":os.environ["PASSWORD_A"]},timeout=8).raise_for_status()
run=next(row["id"] for row in s.get(base+"/runs",timeout=8).json()["runs"] if row["mode"]=="A1")
url=base+"/runs/"+run
reply=s.post(url+"/chat",json={"question":"Which forecast method did this run use?"},timeout=110)
reply.raise_for_status()
key=reply.headers["X-Request-ID"]
summary=s.get(url+"/observability",timeout=10).json()
trace=next(t for t in summary["traces"] if t["request_id"]==key)
assert summary["cloudwatch"] and trace["http"]==200
assert {x["stage"] for x in trace["stages"]}>={"tool.status","llm","retrieval"}
print("TRACE",key,"peak",summary["peak"],"tokens",trace["tokens"],"ms",trace["ms"])
