"""Run shell scripts on the lab host through SSM (no SSH). Never prints credentials or IDs."""
import time

import boto3

session = boto3.Session(profile_name="assignment", region_name="ap-southeast-2")


def host(stack="forecast-lab-host"):
    outputs = session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"][0]["Outputs"]
    return next(x["OutputValue"] for x in outputs if x["OutputKey"] == "Instance")


def send(instance, script, polls=160, every=3):
    ssm = session.client("ssm")
    command = ssm.send_command(InstanceIds=[instance], DocumentName="AWS-RunShellScript",
                               Parameters={"commands": ["set -eu\n" + script]})["Command"]["CommandId"]
    for _ in range(polls):
        time.sleep(every)
        try:
            r = ssm.get_command_invocation(CommandId=command, InstanceId=instance)
        except ssm.exceptions.InvocationDoesNotExist:
            continue
        if r["Status"] in ("Pending", "InProgress", "Delayed"):
            continue
        if r["Status"] != "Success":
            raise RuntimeError(r["StandardOutputContent"][:500] + r["StandardErrorContent"][-850:])
        return r["StandardOutputContent"].strip()
    raise TimeoutError("SSM command did not finish")


# Run a Python file on the host as the service user, with the service environment.
AS_SERVICE = ("systemd-run --quiet --wait --pipe -p User=forecast -p EnvironmentFile=/etc/forecast.env "
              "-p WorkingDirectory={cwd} /opt/forecast/venv/bin/python {script}")
