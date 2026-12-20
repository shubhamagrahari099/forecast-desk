"""Stage a digest-verified release, evaluate a disposable database copy, then promote explicitly."""
import base64
import hashlib
import io
import json
from pathlib import Path
import sys
import time
import zipfile
import boto3

session=boto3.Session(profile_name="assignment",region_name="ap-southeast-2")
cf=session.client("cloudformation")
host=next(x["OutputValue"] for x in cf.describe_stacks(StackName="forecast-lab-host")["Stacks"][0]["Outputs"] if x["OutputKey"]=="Instance")
ssm=session.client("ssm")
files=["workflow.py","app.py","forecast.py","assistant_api.py","local_models.py","index.html",
       "cloud.py","telemetry.py","acceptance.py","GenAI_AWS_Developer_Pack/data/chat_tests.csv"]
def send(script):
    command=ssm.send_command(InstanceIds=[host],DocumentName="AWS-RunShellScript",
        Parameters={"commands":["set -eu\n"+script]})["Command"]["CommandId"]
    for i in range(160):
        time.sleep(3)
        try:
            r=ssm.get_command_invocation(CommandId=command,InstanceId=host)
        except ssm.exceptions.InvocationDoesNotExist:
            continue
        if r["Status"] in ("Pending","InProgress","Delayed"):
            continue
        if r["Status"]!="Success":
            raise RuntimeError(r["StandardOutputContent"][:500]+r["StandardErrorContent"][-850:])
        return r["StandardOutputContent"].strip()
    raise TimeoutError
buf=io.BytesIO()
with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
    for file in files:
        z.writestr(file,Path(file).read_bytes())
# Use a content hash stable across zip timestamps.
digest=hashlib.sha256(b"".join(Path(f).read_bytes() for f in files)).hexdigest()
folder="/opt/forecast-stage-"+digest[:12]
if sys.argv[1]=="stage":
    blob=base64.b64encode(buf.getvalue()).decode()
    for i in range(0,len(blob),15000):
        send(f"mkdir -p {folder}; cd {folder}; echo '{blob[i:i+15000]}' | base64 -d {'>' if i==0 else '>>'} release.zip")
    result=send(f"""cd {folder}
echo '{hashlib.sha256(buf.getvalue()).hexdigest()}  release.zip' | sha256sum -c - >/dev/null
cp /opt/forecast/cloud.py /opt/forecast/telemetry.py .
mkdir -p GenAI_AWS_Developer_Pack/data
cp /opt/forecast/GenAI_AWS_Developer_Pack/data/*.csv /opt/forecast/GenAI_AWS_Developer_Pack/data/faults.json GenAI_AWS_Developer_Pack/data/
/opt/forecast/venv/bin/python -m zipfile -e release.zip .
systemd-run --quiet --wait --pipe -p User=forecast -p EnvironmentFile=/etc/forecast.env -p WorkingDirectory={folder} /opt/forecast/venv/bin/python acceptance.py >report.json || test -s report.json
cat report.json""")
    data=json.loads(result)
    data["revision"]=digest
    Path("evidence/acceptance.json").write_text(json.dumps(data,indent=2))
    for r in data["outcomes"]:
        print(r["case"],r["status"],r["observed"][:110])
    assert len(data["outcomes"])==14 and all(r["status"]=="pass" for r in data["outcomes"])
elif sys.argv[1]=="deploy":
    report=json.loads(Path("evidence/acceptance.json").read_text())
    assert report["revision"]==digest and len(report["outcomes"])==14 and all(r["status"]=="pass" for r in report["outcomes"])
    print(send(f"""cd {folder}
test "$(cat {' '.join(files)} | sha256sum | cut -d' ' -f1)" = "{digest}"
cd /opt/forecast
backup=$(mktemp -d /opt/forecast-backup-XXXXXX)
cp app.py forecast.py assistant_api.py local_models.py cloud.py telemetry.py index.html "$backup/"
if test -f workflow.py; then cp workflow.py "$backup/"; fi
venv/bin/python -c 'import sqlite3;sqlite3.connect("/var/lib/forecast/jobs.sqlite").backup(sqlite3.connect("'"$backup"'/jobs.sqlite"))'
echo "$backup"
cp {folder}/*.py {folder}/index.html .
cp {folder}/GenAI_AWS_Developer_Pack/data/chat_tests.csv GenAI_AWS_Developer_Pack/data/
systemctl restart forecast-api forecast-worker
if ! curl --retry 12 --retry-connrefused --retry-delay 2 -fsS http://127.0.0.1:8000/config || ! systemd-run --quiet --wait --pipe -p User=forecast -p EnvironmentFile=/etc/forecast.env -p WorkingDirectory=/opt/forecast /opt/forecast/venv/bin/python check_monitor.py; then
  cp "$backup"/*.py "$backup/index.html" .
  systemctl restart forecast-api forecast-worker
  exit 1
fi
systemctl is-active forecast-worker"""))
