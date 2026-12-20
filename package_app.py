"""Build a deployment archive without developer data or credentials."""
import zipfile
import hashlib
from pathlib import Path

files = ["workflow.py","acceptance.py","GenAI_AWS_Developer_Pack/data/chat_tests.csv","telemetry.py","local_models.py","install_models.sh","host_check.py","GenAI_AWS_Developer_Pack/check_results.py","GenAI_AWS_Developer_Pack/data/demand.csv","check_access.py","app.py","assistant_api.py","forecast.py","cloud.py","index.html","requirements.txt",
         "GenAI_AWS_Developer_Pack/data/runbook.csv","GenAI_AWS_Developer_Pack/data/faults.json"]
with zipfile.ZipFile("forecast.zip","w") as archive:
    for filename in files:
        archive.write(filename)
print(hashlib.sha256(Path("forecast.zip").read_bytes()).hexdigest())
