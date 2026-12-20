"""Compare chat prompt v1 and v2 on C02, C04, C10 and C11 with the same model and harness.

Runs scripts/acceptance.py once per version (each on its own fresh database copy), saves the outcomes to
evidence/prompt-v1.json and evidence/prompt-v2.json, then writes evidence/prompt-comparison.json.
Uses whatever chat path is configured: Bedrock, else the external API (LLM_API_*), else local models."""
import json
import os
import subprocess
import sys
from pathlib import Path

import report

ROOT = Path(__file__).resolve().parent.parent

for version in ("v1", "v2"):
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "acceptance.py")], stdout=subprocess.PIPE, text=True,
                         env=dict(os.environ, CHAT_PROMPT=version))
    data = json.loads(out.stdout)
    data["prompt"] = version
    (ROOT / f"evidence/prompt-{version}.json").write_text(json.dumps(data, indent=2))
    print(version, " ".join(o["case"] + ":" + o["status"] for o in data["outcomes"]))

comparison = report.prompt_comparison()
(ROOT / "evidence/prompt-comparison.json").write_text(json.dumps(comparison, indent=2, default=list))
for row in comparison["cases"]:
    for v in ("v1", "v2"):
        r = row[v]
        print(row["case"], v, "pass" if r["passed"] else "FAIL", r["scores"], "|", (r["answer"] or "")[:90])
print("totals", comparison["totals"])
