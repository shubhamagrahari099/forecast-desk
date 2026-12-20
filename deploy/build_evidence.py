"""Two isolated hosted builds. A broken test assertion exists only in the first archive."""
import boto3
import io
import hashlib
import time
import zipfile
import json
from pathlib import Path

def run():
    session=boto3.Session(profile_name="assignment",region_name="ap-southeast-2")
    cf=session.client("cloudformation")
    bucket=next(x["OutputValue"] for x in cf.describe_stacks(StackName="forecast-lab-data")["Stacks"][0]["Outputs"] if x["OutputKey"]=="Uploads")
    cb=session.client("codebuild")
    logs=session.client("logs")
    root=Path(__file__).resolve().parent.parent
    data=root/"GenAI_AWS_Developer_Pack"
    # Package, entry points, tests and scripts; buildspec.yml must sit at the archive root.
    sources=[*root.glob("*.py"),*(root/"forecast_app").rglob("*.py"),*(root/"tests").glob("*.py"),
        *(root/"scripts").glob("*.py"),*(root/"deploy").glob("*.py"),*(root/"deploy"/"host").glob("*.py"),
        root/"index.html",root/"requirements.txt",root/"pytest.ini",root/"deploy"/"install_models.sh",
        data/"check_results.py",*(data/"data").glob("*.*"),*(root/"evidence"/"results").glob("*.*"),
        *(root/"evidence").glob("prompt-*.json")]
    for label in ("negative","fixed"):
        raw=io.BytesIO()
        with zipfile.ZipFile(raw,"w",zipfile.ZIP_DEFLATED) as z:
            for p in sources:
                if p.name.startswith("."):continue
                content=p.read_bytes()
                if label=="negative" and p.name=="test_local.py":
                    assert b"status_code==401" in content
                    content=content.replace(b"status_code==401",b"status_code==200",1)
                z.writestr(str(p.relative_to(root)),content)
            z.writestr("buildspec.yml",(root/"deploy"/"buildspec.yml").read_bytes())
        key="forecast-ci/"+label+".zip"
        session.client("s3").put_object(Bucket=bucket,Key=key,Body=raw.getvalue())
        job=cb.start_build(projectName="forecast-lab-ci",sourceLocationOverride=bucket+"/"+key)["build"]
        while True:
            job=cb.batch_get_builds(ids=[job["id"]])["builds"][0]
            if job["buildComplete"]:break
            time.sleep(8)
        events=logs.get_log_events(logGroupName="/forecast-lab/ci",logStreamName=job["logs"]["streamName"],limit=120)["events"]
        lines=[x["message"].strip()[:200] for x in events if any(k in x["message"] for k in ("FAILED test","assert 401"," failed,", " passed,", "ERROR:", "Phase complete: BUILD"))]
        result=dict(build=job["id"],status=job["buildStatus"],source_sha256=hashlib.sha256(raw.getvalue()).hexdigest(),
                    test_only_mutation=label=="negative",log=lines)
        print(result,flush=True)
        (root/"evidence"/("ci-"+label+".json")).write_text(json.dumps(result,indent=2))
        if label=="negative":
            assert job["buildStatus"]=="FAILED" and any("test_local" in x for x in lines)
        else:assert job["buildStatus"]=="SUCCEEDED"

if __name__=="__main__":
    run()
