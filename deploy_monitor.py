"""Deploy a narrowly scoped API revision via SSM. Do not touch the worker or database."""
import base64
import hashlib
import io
from pathlib import Path
import time
import zipfile
import boto3

files=["app.py","telemetry.py","assistant_api.py","local_models.py","index.html","check_monitor.py"]
buffer=io.BytesIO()
with zipfile.ZipFile(buffer,"w",zipfile.ZIP_DEFLATED) as z:
    for filename in files:
        z.write(filename)
payload=buffer.getvalue()
script="""set -eu
cd /opt/forecast
backup=$(mktemp -d /opt/forecast-backup-XXXXXX)
cp app.py local_models.py assistant_api.py index.html /etc/forecast.env "$backup/"
echo '%s' | base64 -d >"$backup/monitor.zip"
echo "%s  $backup/monitor.zip" | sha256sum -c -
venv/bin/python -m zipfile -e "$backup/monitor.zip" .
venv/bin/python -m py_compile app.py telemetry.py assistant_api.py local_models.py
sed -i '/^CW_EXPORT=/d' /etc/forecast.env
echo 'CW_EXPORT=1' >> /etc/forecast.env
systemctl restart forecast-api
if ! curl --retry 10 --retry-delay 2 --retry-connrefused -fsS http://127.0.0.1:8000/config ; then
  cp "$backup/forecast.env" /etc/forecast.env
  cp "$backup/app.py" "$backup/local_models.py" "$backup/assistant_api.py" "$backup/index.html" .
  systemctl restart forecast-api
  exit 1
fi
systemctl is-active forecast-worker
systemd-run --quiet --wait --pipe -p User=forecast -p EnvironmentFile=/etc/forecast.env -p WorkingDirectory=/opt/forecast /opt/forecast/venv/bin/python check_monitor.py
"""%(base64.b64encode(payload).decode(),hashlib.sha256(payload).hexdigest())

session=boto3.Session(profile_name="assignment",region_name="ap-southeast-2")
cf=session.client("cloudformation")
host=next(x["OutputValue"] for x in cf.describe_stacks(StackName="forecast-lab-host")["Stacks"][0]["Outputs"] if x["OutputKey"]=="Instance")
ssm=session.client("ssm")
cmd=ssm.send_command(InstanceIds=[host],DocumentName="AWS-RunShellScript",Parameters={"commands":[script]})["Command"]["CommandId"]
for i in range(120):
    time.sleep(3)
    try:
        r=ssm.get_command_invocation(CommandId=cmd,InstanceId=host)
    except ssm.exceptions.InvocationDoesNotExist:
        continue
    if r["Status"] not in ["Pending","InProgress","Delayed"]:
        print(r["Status"],r["StandardOutputContent"][-500:])
        if r["Status"]!="Success":
            print(r["StandardErrorContent"][-300:])
            raise SystemExit(1)
        break
else:
    raise SystemExit("Timeout waiting for SSM")
