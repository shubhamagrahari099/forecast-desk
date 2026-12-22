"""Code-level guardrails. The model proposes; these functions decide what may be shown.

- Citations must be current, retrieved for this question and include any required policy.
- Numbers in a non-Bedrock answer must come from the status tool, the rules or the question.
- Write requests are refused before any model call; revenue questions are always declined.
"""
import json
import re

# How forecasts are made (P01). Shared by retrieval and the guided reply so citations stay retrievable.
METHOD = (r"method|formula|calculat|average|\bmean\b|predict|"
          r"forecasts? (is |are )?(being )?(work|made|done|comput|generat|produc|derived)|"
          r"how (do|does|did|is|are) (the |a |this |your |it )?forecasts?\b(?! fail| run)|"
          # typo-tolerant: "how the forecst ius being ,made", "forcast getting calculated"
          r"fo?re?c?a?st\w*\W+(\w+\W+){0,3}(made|make|calculat|comput|generat|produc|creat|derived)|"
          r"being (done|made|calculat|comput|generat|produc|predict)")
RETRY = r"retr(y|ie)|attempt"
STATUS = r"finish|status|progress|complete|success|done|fail|error|wrong|what about now|how is it going"
FAILURE = r"fail|error|wrong"
REVENUE = r"revenue|profit|price|money"
WRITE = r"\b(retry now|rerun|execute|cancel|delete|restart)\b"

READ_ONLY_REPLY = "Read-only access. No changes made."
REVENUE_REPLY = "Revenue cannot be determined from demand and forecast data."
POLICY_ID = re.compile(r"\bP\d+\b")
# Standalone numbers only: digits inside run IDs (ByH5mT...) or series IDs (S0005) are not counts.
NUMBER = re.compile(r"(?<!\w)\d+(?!\w)")


def is_write_request(question):
    return bool(re.search(WRITE, question, re.I))


def required_policies(question):
    q = question.lower()
    if re.search(RETRY, q):
        return ["P03", "P04"]
    if re.search(METHOD, q):
        return ["P01"]
    return []


def citations_ok(out, retrieved, required=()):
    answer, ids = out.get("answer"), out.get("citations")
    return (isinstance(answer, str) and bool(answer.strip()) and isinstance(ids, list)
            and all(isinstance(i, str) and i in retrieved for i in ids)
            and set(POLICY_ID.findall(answer)).issubset(ids) and set(required).issubset(ids))


def numbers_ok(answer, info, retrieved, question, required=()):
    """No invented counts. Status answers give the real count; failure answers name each failed series."""
    q = question.lower()
    evidence = json.dumps(info) + " ".join(retrieved.values()) + question
    allowed = set(re.findall(r"\d+", evidence))
    found = set(NUMBER.findall(POLICY_ID.sub("", answer).replace(",", "")))
    status_question = bool(re.search(STATUS, q)) and not required
    if status_question and re.search(FAILURE, q):
        # "What failed?": name every failed series (and give the count when they are too many to list).
        errors = info["errors"]
        counts = (all(e["sid"] in answer for e in errors[:5])
                  and (len(errors) <= 5 or str(info["failed"]) in found))
    else:
        counts = not status_question or str(info["success"]) in found
    return found <= allowed and counts


def rejection(out, info, retrieved, question, required=()):
    """None if acceptable, else the name of the failed check."""
    if not citations_ok(out, retrieved, required):
        return "citations"
    if not numbers_ok(out["answer"], info, retrieved, question, required):
        return "numbers"
    return None


def final_checks(answer, ids, sources, question, required):
    """Applied to every provider's answer, Bedrock included. Returns (answer, ids) or raises ValueError."""
    if (not isinstance(answer, str) or not isinstance(ids, list)
            or any(not isinstance(i, str) or i not in sources for i in ids)
            or not set(POLICY_ID.findall(answer)).issubset(ids)):
        raise ValueError("Unverified answer")
    if re.search(REVENUE, question.lower()):
        return REVENUE_REPLY, []
    if required and not set(required).issubset(ids):
        raise ValueError("Missing supporting policy")
    return answer, ids
