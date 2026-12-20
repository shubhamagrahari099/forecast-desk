"""Run against forecast-lab-data with a dedicated Mac database."""
import os
import sys
import secrets
from pathlib import Path
import boto3

def configure():
    os.environ.update(AWS_PROFILE="assignment",AWS_DEFAULT_REGION="ap-southeast-2")
    stack=boto3.client("cloudformation").describe_stacks(StackName="forecast-lab-data")["Stacks"][0]
    if stack["StackStatus"]!="CREATE_COMPLETE":
        raise SystemExit(stack["StackStatus"])
    outputs={x["OutputKey"]:x["OutputValue"] for x in stack["Outputs"]}
    os.environ.update(FORECAST_MODE="aws",FORECAST_DB=str(Path("live.sqlite").resolve()),
        UPLOAD_BUCKET=outputs["Uploads"],QUEUE_URL=outputs["Queue"],ENABLE_CHAT="0")
    for user in "AB":
        os.environ.setdefault("PASSWORD_"+user,secrets.token_hex(16))
    return outputs

def exercise():
    import requests
    import subprocess
    import time
    import csv
    import fcntl
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    from app import app
    import forecast as f
    import cloud
    lock=open(str(f.DB)+".lock","a")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    client=TestClient(app)
    client.post("/login/A",headers={"password":os.environ["PASSWORD_A"]}).raise_for_status()
    origin="http://127.0.0.1:8000"
    raw=(f.DATA/"demand.csv").read_bytes()
    folder=Path("aws-results")
    folder.mkdir(exist_ok=True)
    db=f.connect()
    with db:
        db.execute("update tasks set status='pending',attempts=attempts-1 where status='running'")
    with ThreadPoolExecutor(f.SLOTS) as pool:
        for mode in ("A1","A2"):
            t=client.post("/uploads").json()
            res=requests.post(t["url"],data=t["fields"],files={"file":("demand.csv",raw,"text/csv")},
                              headers={"Origin":origin},timeout=30)
            print(mode,"S3 POST",res.status_code,"CORS",res.headers.get("Access-Control-Allow-Origin")==origin)
            if not res.ok:
                from xml.etree import ElementTree
                raise SystemExit(ElementTree.fromstring(res.content).findtext("Code"))
            r=client.post("/runs",params={"upload":t["token"],"mode":mode})
            r.raise_for_status()
            path=r.json()["status_url"]
            print(mode,"accepted",r.status_code,"duplicate",r.json()["duplicate"])
            for i in range(800):
                busy=cloud.consume(db,pool,f.process,f.SLOTS,.02,1)
                if i%50==0 or not busy:
                    info=client.get(path).json()
                    print(mode,info["success"],info["failed"],info["pending"])
                    if not busy and info["status"]!="processing":
                        break
            else:
                raise SystemExit("Incomplete")
            for kind,suffix in (("results",""),("events","-events")):
                response=client.get(path+"/"+kind+".csv")
                response.raise_for_status()
                (folder/(mode+suffix+".csv")).write_bytes(response.content)
            subprocess.run([sys.executable,f.DATA.parent/"check_results.py",mode,folder/(mode+".csv")],check=True)
            peak=active=0
            with (folder/(mode+"-events.csv")).open() as file:
                for row in csv.DictReader(file):
                    active+=int(row["event"]=="start")-int(row["event"] in ("retry","success","quarantined"))
                    peak=max(peak,active)
            print(mode,"peak",peak)
            assert 0<peak<=8 and active==0

if __name__=="__main__":
    configure()
    if sys.argv[1:]==["test"]:
        exercise()
    elif sys.argv[1:]==["worker"]:
        import forecast
        forecast.setup()
        forecast.drain(continuous=True)
    elif sys.argv[1:]==["api"]:
        import uvicorn
        for user in "AB":
            if not os.getenv("LIVE_PASSWORD_"+user):
                raise SystemExit("Set LIVE_PASSWORD_A and LIVE_PASSWORD_B")
            os.environ["PASSWORD_"+user]=os.environ["LIVE_PASSWORD_"+user]
        uvicorn.run("app:app",host="127.0.0.1",port=8000)
