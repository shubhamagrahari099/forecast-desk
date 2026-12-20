"""Check only the deployed lab host over SSM. Do not print credentials or resource IDs."""
import time
import boto3
from botocore.exceptions import ClientError

cf=boto3.client("cloudformation")
ssm=boto3.client("ssm")
stack="forecast-lab-host"
previous=None
for _ in range(70):
    data=cf.describe_stacks(StackName=stack)["Stacks"][0]
    state=data["StackStatus"]
    if previous!=state:
        print(state)
        previous=state
    if state=="CREATE_COMPLETE":
        break
    if "ROLLBACK" in state or "FAILED" in state:
        for e in cf.describe_stack_events(StackName=stack)["StackEvents"]:
            if e["ResourceStatus"]=="CREATE_FAILED":
                print(e["LogicalResourceId"],e.get("ResourceStatusReason","")[:150])
        raise SystemExit(1)
    time.sleep(6)
else:
    raise SystemExit("Stack not ready")
host=next(x["OutputValue"] for x in data["Outputs"] if x["OutputKey"]=="Instance")
for _ in range(50):
    nodes=ssm.describe_instance_information(Filters=[dict(Key="InstanceIds",Values=[host])])["InstanceInformationList"]
    if nodes and nodes[0]["PingStatus"]=="Online":
        break
    time.sleep(6)
else:
    raise SystemExit("SSM not online")
print("SSM online")
script="""set -e
cloud-init status --wait >/dev/null || true
systemctl is-active forecast-api forecast-worker
cd /opt/forecast
curl --retry 15 --retry-connrefused --retry-delay 2 -fsS http://127.0.0.1:8000/config
systemd-run --quiet --wait --pipe -p User=forecast -p EnvironmentFile=/etc/forecast.env -p WorkingDirectory=/opt/forecast /opt/forecast/venv/bin/python deploy/host/host_check.py
"""
cmd=ssm.send_command(InstanceIds=[host],DocumentName="AWS-RunShellScript",Parameters={"commands":[script]})["Command"]["CommandId"]
for _ in range(150):
    time.sleep(5)
    try:
        result=ssm.get_command_invocation(CommandId=cmd,InstanceId=host)
    except ssm.exceptions.InvocationDoesNotExist:
        continue
    if result["Status"] in ("Pending","InProgress","Delayed"):
        continue
    print(result["Status"],result["StandardOutputContent"][:500])
    if result["Status"]!="Success":
        print(result["StandardErrorContent"][-350:])
        raise SystemExit(1)
    break
else:
    raise SystemExit("Verification timeout")
