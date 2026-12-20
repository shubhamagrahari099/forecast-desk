"""Read-only questions against the existing EC2 forecast."""
import os
import requests

api="http://127.0.0.1:8000"
s=requests.Session()
s.post(api+"/login/A",headers={"password":os.environ["PASSWORD_A"]},timeout=5).raise_for_status()
runs=s.get(api+"/runs",timeout=5).json()["runs"]
run=next(row["id"] for row in runs if row["mode"]=="A1")
for question in ("How did this run finish?", "What forecast method did it use?"):
    response=s.post(api+"/runs/"+run+"/chat",json={"question":question},timeout=110)
    response.raise_for_status()
    answer=response.json()
    print(answer["chat_model"],answer["embedding_model"],answer["answer"][:150],list(answer["sources"]))
    if "method" in question:
        assert "P01" in answer["sources"]
