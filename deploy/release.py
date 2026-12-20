"""Stage a digest-verified release, evaluate it on a disposable database copy, then promote explicitly.

    python deploy/release.py stage    copy the package to a staging folder on the host and run the
                                      C01-C14 acceptance harness there -> evidence/acceptance.json
    python deploy/release.py deploy   only if that report passed for this exact revision: back up
                                      /opt/forecast, swap in the package, restart, check, roll back on failure
"""
import base64
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

from package_app import ROOT, runtime_files
from ssm import AS_SERVICE, host, send

files = [f for f in runtime_files() if f != "GenAI_AWS_Developer_Pack/data/demand.csv"]   # already on host
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    for name in files:
        z.writestr(name, (ROOT / name).read_bytes())
# Content hash, stable across zip timestamps.
digest = hashlib.sha256(b"".join((ROOT / f).read_bytes() for f in files)).hexdigest()
folder = "/opt/forecast-stage-" + digest[:12]
report_path = ROOT / "evidence" / "acceptance.json"
instance = host()

if sys.argv[1:] == ["stage"]:
    blob = base64.b64encode(buf.getvalue()).decode()
    for i in range(0, len(blob), 15000):
        send(instance, f"mkdir -p {folder}; cd {folder}; echo '{blob[i:i+15000]}' | base64 -d "
                       f"{'>' if i == 0 else '>>'} release.zip")
    result = send(instance, f"""cd {folder}
echo '{hashlib.sha256(buf.getvalue()).hexdigest()}  release.zip' | sha256sum -c - >/dev/null
/opt/forecast/venv/bin/python -m zipfile -e release.zip .
cp /opt/forecast/GenAI_AWS_Developer_Pack/data/demand.csv GenAI_AWS_Developer_Pack/data/
chown -R forecast {folder}
{AS_SERVICE.format(cwd=folder, script="scripts/acceptance.py")} >report.json || test -s report.json
cat report.json""")
    data = json.loads(result)
    data["revision"] = digest
    report_path.write_text(json.dumps(data, indent=2))
    for r in data["outcomes"]:
        print(r["case"], r["status"], (r["observed"] or "")[:110])
    assert len(data["outcomes"]) == 14 and all(r["status"] == "pass" for r in data["outcomes"])

elif sys.argv[1:] == ["deploy"]:
    report = json.loads(report_path.read_text())
    assert report["revision"] == digest, "Stage this revision first"
    assert len(report["outcomes"]) == 14 and all(r["status"] == "pass" for r in report["outcomes"])
    check = AS_SERVICE.format(cwd="/opt/forecast", script="deploy/host/check_monitor.py")
    print(send(instance, f"""cd {folder}
test "$(cat {' '.join(files)} | sha256sum | cut -d' ' -f1)" = "{digest}"
cd /opt/forecast
backup=$(mktemp -d /opt/forecast-backup-XXXXXX)
tar -C /opt/forecast --exclude=./venv -cf "$backup/app.tar" .
venv/bin/python -c 'import sqlite3;sqlite3.connect("/var/lib/forecast/jobs.sqlite").backup(sqlite3.connect("'"$backup"'/jobs.sqlite"))'
echo "$backup"
restore() {{
  find /opt/forecast -mindepth 1 -maxdepth 1 ! -name venv -exec rm -rf {{}} +
  tar -C /opt/forecast -xf "$backup/app.tar"
  systemctl restart forecast-api forecast-worker
}}
# Flat modules from the pre-package layout are replaced by forecast_app/.
rm -rf forecast_app deploy/host scripts
rm -f workflow.py assistant_api.py cloud.py telemetry.py local_models.py acceptance.py \\
      host_check.py check_monitor.py check_chat_host.py check_access.py install_models.sh
venv/bin/python -m zipfile -e {folder}/release.zip .
systemctl restart forecast-api forecast-worker
if ! curl --retry 12 --retry-connrefused --retry-delay 2 -fsS http://127.0.0.1:8000/config || ! {check}; then
  restore
  exit 1
fi
systemctl is-active forecast-worker"""))

else:
    raise SystemExit(__doc__)
