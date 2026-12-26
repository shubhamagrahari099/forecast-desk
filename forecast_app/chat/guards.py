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


# Match a count and its outcome together. A number elsewhere in the evidence
# (including the user's question) cannot justify assigning it to another field.
_OUTCOME = r"\b(?:success(?:es|ful(?:ly)?)?|succeeded|failed|failures?|unsuccessful)\b"
_UNITS = r"(?:tasks?|forecasts?|series|jobs?|predictions?|records?|rows?)"
_COUNT = r"(?<!\w)\d+(?!\w)"
_CLAIM = re.compile(
    rf"(?P<count>{_COUNT})(?:\s*(?:out of|of|/)\s*{_COUNT})?"
    rf"(?:\s+{_UNITS})?(?:\s+(?:were|was|have|has|are))?"
    rf"(?:\s+(?:completed|generated))?\s+(?P<outcome>{_OUTCOME})"
    rf"|(?P<label>{_OUTCOME})(?:\s+{_UNITS})?(?:\s+count)?"
    rf"\s*(?:[:=|–—-]|of\b|is\b|was\b|were\b|are\b)?\s*(?P<value>{_COUNT})",
    re.I,
)


def counts_match(text, info, require_success=False):
    success_seen = False
    for match in _CLAIM.finditer(text):
        label = match["outcome"] or match["label"]
        field = "success" if label.lower().startswith("succ") else "failed"
        success_seen |= field == "success"
        if (match["count"] or match["value"]) != str(info.get(field)):
            return False
    return not require_success or success_seen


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
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", answer)
    text = text.replace("*", "").replace("`", "")
    # A bare numeric answer is allowed for a direct count question. Otherwise
    # status replies must explicitly identify their successful count.
    bare = text.strip().rstrip(".") == str(info["success"]) if kind == "status" else False
    if not counts_match(text, info, require_success=kind == "status" and not bare):
        return False
    found = set(NUMBER.findall(POLICY_ID.sub("", text)))
    if kind == "failure":
        # "What failed?": name every failed series (and give the count when they are too many to list).
        errors = info["errors"]
        counts = (all(e["sid"] in answer for e in errors[:5])
                  and (len(errors) <= 5 or str(info["failed"]) in found))
        if not counts:
            return False
    return found <= allowed


def rejection(out, info, retrieved, question, required, kind):
    """None if acceptable, else the name of the failed check."""
    if not citations_ok(out, retrieved, required):
        return "citations"
    if not numbers_ok(out["answer"], info, retrieved, question, kind):
        return "numbers"
    return None
