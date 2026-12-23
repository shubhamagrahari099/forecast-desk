"""Code-level guardrails. The model proposes; these functions decide what may be shown.

- Citations must be current, retrieved for this question and include any required policy.
- Numbers must come from the status tool, the rules or the question.
- The server maps classified questions to required policies.
"""

import json
import re

READ_ONLY_REPLY = "Read-only access. No changes made."
REVENUE_REPLY = "Revenue cannot be determined from demand and forecast data."
POLICY_ID = re.compile(r"\bP\d+\b")
# Standalone numbers only: digits inside run IDs (ByH5mT...) or series IDs (S0005) are not counts.
NUMBER = re.compile(r"(?<!\w)\d+(?!\w)")


def required_policies(kind):
    return {"retry": ["P03", "P04"], "method": ["P01"]}.get(kind, [])


def citations_ok(out, retrieved, required=()):
    answer, ids = out.get("answer"), out.get("citations")
    return (isinstance(answer, str) and bool(answer.strip()) and isinstance(ids, list)
            and all(isinstance(i, str) and i in retrieved for i in ids)
            and set(POLICY_ID.findall(answer)).issubset(ids) and set(required).issubset(ids))


def numbers_ok(answer, info, retrieved, question, kind="other"):
    """No invented counts. Status answers give the real count; failure answers name each failed series."""
    evidence = json.dumps(info) + " ".join(retrieved.values()) + question
    allowed = set(re.findall(r"\d+", evidence))
    found = set(NUMBER.findall(POLICY_ID.sub("", answer).replace(",", "")))
    if kind == "failure":
        # "What failed?": name every failed series (and give the count when they are too many to list).
        errors = info["errors"]
        counts = (all(e["sid"] in answer for e in errors[:5])
                  and (len(errors) <= 5 or str(info["failed"]) in found))
    else:
        counts = kind != "status" or str(info["success"]) in found
    return found <= allowed and counts


def rejection(out, info, retrieved, question, required, kind):
    """None if acceptable, else the name of the failed check."""
    if not citations_ok(out, retrieved, required):
        return "citations"
    if not numbers_ok(out["answer"], info, retrieved, question, kind):
        return "numbers"
    return None
