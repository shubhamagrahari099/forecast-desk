"""Build forecast.zip, the EC2 deployment archive, without developer data or credentials.

runtime_files() is the single manifest of what the host needs; deploy/release.py ships the same set.
Prints the archive's sha256 (the Digest parameter of deploy/stack.yaml)."""
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACK = "GenAI_AWS_Developer_Pack"


def runtime_files():
    files = ["app.py", "forecast.py", "index.html", "requirements.txt",
             "scripts/acceptance.py", "scripts/check_access.py", "deploy/install_models.sh",
             f"{PACK}/check_results.py"]
    files += [str(p.relative_to(ROOT)) for p in sorted((ROOT / "forecast_app").rglob("*.py"))]
    files += [str(p.relative_to(ROOT)) for p in sorted((ROOT / "deploy" / "host").glob("*.py"))]
    files += [f"{PACK}/data/{name}" for name in ("demand.csv", "chat_tests.csv", "runbook.csv", "faults.json")]
    return files


def build(target=ROOT / "forecast.zip"):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in runtime_files():
            archive.write(ROOT / name, name)
    return hashlib.sha256(Path(target).read_bytes()).hexdigest()


if __name__ == "__main__":
    print(build())
