"""Last-resort reply: classify the intent, then fill a fixed template from the status tool."""
import re

from . import guards, providers


def intent(question):
    q = question.lower()
    # Explicit keywords decide first; the small classifier is only consulted when none match.
    if re.search(guards.REVENUE, q):
        return "other"
    if re.search(guards.RETRY, q):
        return "retry"
    if re.search(guards.METHOD, q):
        return "method"
    if re.search(guards.FAILURE, q):
        return "failure"
    if re.search(guards.STATUS, q):
        return "status"
    return providers.local(question=question)["value"]


def reply(question, info, ranked):
    label = intent(question)
    ids = []
    if label == "method":
        ids = ["P01"]
        answer = "The next-day forecast averages the latest seven daily observations."
    elif label == "retry":
        ids = ["P03", "P04"]
        answer = ("Temporary failures allow three attempts total. Only eligible failures can be retried. "
                  "Exhausted failures stay for review.")
    elif label in ("failure", "status"):
        answer = ("{status}. {success} successful, {failed} failed, {running} running, "
                  "{pending} pending out of {total}.").format(**info)
        for item in info["errors"][:5]:
            answer += f" {item['sid']}: {item['error']} after {item['attempts']} attempts."
        if info["status"] == "partial":
            ids = ["P07"]
        elif info["status"] == "processing":
            ids = ["P08"]
    else:
        answer = "I can help with this run’s status, failures, retry policy or forecast method."
    sources = {k: v for k, v, _ in ranked if k in ids}
    return {"answer": answer, "citations": ids}, sources
