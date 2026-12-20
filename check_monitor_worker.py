"""Run from the instance as the app user, with the service environment loaded."""
import csv
import os
import subprocess
import sys
import time
from pathlib import Path
import requests

base="http://127.0.0.1:8000"
session=requests.Session()
session.post(base+"/login/A",headers={"password":os.environ["PASSWORD_A"]},timeout=10).raise_for_status()
ticket=session.post(base+"/uploads",timeout=10).json()
data=Path("GenAI_AWS_Developer_Pack/data/demand.csv").read_bytes()
post=requests.post(ticket["url"],data=ticket["fields"],files={"file":("demand.csv",data,"text/csv")},
                   headers={"Origin":base},timeout=30)
assert post.status_code==204
submission=session.post(base+"/runs",params={"mode":"A2","upload":ticket["token"]},timeout=20)
assert submission.status_code==202
path=base+submission.json()["status_url"]
for i in range(450):
    info=session.get(path,timeout=10).json()
    if info["status"]!="processing":
        break
    time.sleep(1)
assert info["success"]==999 and info["failed"]==1
dest=Path("/var/lib/forecast")
for kind,file in [("results","A2.csv"),("events","A2-events.csv")]:
    r=session.get(path+"/"+kind+".csv",timeout=10)
    r.raise_for_status()
    (dest/file).write_bytes(r.content)
subprocess.run([sys.executable,"GenAI_AWS_Developer_Pack/check_results.py","A2",dest/"A2.csv"],check=True)
active=peak=0
with (dest/"A2-events.csv").open() as file:
    for event in csv.DictReader(file):
        active+=1 if event["event"]=="start" else -int(event["event"] in ("success","retry","quarantined"))
        peak=max(peak,active)
print("EC2 A2 peak",peak)
assert 0<peak<=8 and active==0
report=session.get(path+"/observability",timeout=8).json()
print("Origin",report["origin"],"retries",report["retries"],"duplicates",report["duplicates"])
assert report["peak"]==peak and report["retries"]==4
