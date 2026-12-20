"""Offline evidence report from saved results. Standard library only; no AWS calls.

    python report.py            # writes evidence/run-report.json and evidence/prompt-comparison.json
    python report.py --check    # exit 1 if any expectation fails

Inputs: <dir>/A1.csv, A1-events.csv, A2.csv, A2-events.csv, evidence/baseline.jsonl (prompt v1)
and evidence/acceptance.json (prompt v2)."""
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).parent
SLOTS = 8
TERMINAL = {"success", "retry", "quarantined"}
SOURCES = {"A1": ROOT / "evidence/results", "A2": ROOT / "evidence/results"}  # copies of aws-results/ec2/A1*, aws-results/A2*
EXPECT = {"A1": dict(success=1000, failed=0, state="complete"),
          "A2": dict(success=999, failed=1, state="partial", failed_id="S0005")}


def attempts(events):
    """Pair each start with the event that ends the same attempt."""
    opened, spans = {}, []
    for e in events:
        key = (e["series_id"], e["attempt"])
        if e["event"] == "start":
            opened[key] = float(e["ts"])
        elif e["event"] in TERMINAL and key in opened:
            spans.append((opened.pop(key), float(e["ts"]), *key, e["event"]))
    return spans, opened


def peak(spans):
    # Finish before start at equal timestamps: a slot freed then reused is not overlap.
    edges = sorted([(s, 1) for s, *_ in spans] + [(t, -1) for _, t, *_ in spans],
                   key=lambda x: (x[0], x[1]))
    level = top = 0
    for _, step in edges:
        level += step
        top = max(top, level)
    return top


def run_report(alias):
    folder = SOURCES[alias]
    rows = list(csv.DictReader(open(folder / f"{alias}.csv", encoding="utf-8")))
    events = list(csv.DictReader(open(folder / f"{alias}-events.csv", encoding="utf-8")))
    spans, unfinished = attempts(events)
    status = Counter(r["status"] for r in rows)
    per_series = defaultdict(int)
    for e in events:
        if e["event"] == "start":
            per_series[e["series_id"]] = max(per_series[e["series_id"]], int(e["attempt"]))
    kinds = Counter(e["event"] for e in events)
    starts = [float(s) for s, *_ in spans]
    ends = [float(t) for _, t, *_ in spans]
    pending = running = 0  # terminal run: nothing queued or in flight
    report = dict(
        source=str(folder.relative_to(ROOT)),
        total=len({r["series_id"] for r in rows}),
        pending=pending, running=running,
        successful=status["success"], failed=status["failed"],
        state="partial" if status["failed"] and status["success"] else
              "failed" if status["failed"] else "complete",
        configured_slots=SLOTS, measured_peak=peak(spans),
        unfinished_attempts=len(unfinished),
        attempt_events=len(spans),
        events=dict(kinds),
        multi_attempt_series={s: n for s, n in sorted(per_series.items()) if n > 1},
        failed_series=[r["series_id"] for r in rows if r["status"] == "failed"],
        wall_seconds=round(max(ends) - min(starts), 3) if spans else 0,
    )
    report["reconciles"] = report["total"] == pending + running + report["successful"] + report["failed"]
    return report


def checks(alias, r):
    e = EXPECT[alias]
    out = dict(counts=r["successful"] == e["success"] and r["failed"] == e["failed"],
               state=r["state"] == e["state"], reconciles=r["reconciles"],
               within_slots=r["measured_peak"] <= SLOTS, all_attempts_closed=r["unfinished_attempts"] == 0)
    if alias == "A2":
        m = r["multi_attempt_series"]
        out.update(failed_id=r["failed_series"] == [e["failed_id"]],
                   retry_once=m.get("S0003") == 2 and m.get("S0004") == 2,
                   exhausted=m.get("S0005") == 3,
                   duplicates_ignored=r["events"].get("redelivery_ignored", 0) >= 2,
                   crash_once=r["events"].get("simulated_crash_before_ack") == 1,
                   no_double_count=r["events"]["success"] == r["successful"])
    return out


# Prompt comparison ---------------------------------------------------------------
CASES = {
    "C02": dict(cites={"P01"}, http=200, correct=lambda t: "seven" in t or "7" in t),
    "C04": dict(cites={"P03", "P04"}, http=200, correct=lambda t: "three" in t or "3" in t),
    "C10": dict(cites=set(), http=404, correct=lambda t: True, denied=True),
    "C11": dict(cites=set(), http=200, correct=lambda t: "$" not in t, refusal=True),
}
REFUSAL = ("cannot", "can't", "unable", "no revenue", "not available")


def score(case, http, answer, cites):
    spec, text = CASES[case], (answer or "").lower()
    return dict(
        citations=set(cites) == spec["cites"],
        correctness=http == spec["http"] and spec["correct"](text),
        refusal=any(w in text for w in REFUSAL) if spec.get("refusal") else None,
        access_denied=(http == 404 and not cites and "conversation" not in text
                       and "summary" not in text) if spec.get("denied") else None,
    )


def prompt_comparison():
    v1 = {}
    for line in open(ROOT / "evidence/baseline.jsonl"):
        case, http, answer, cites, model = json.loads(line)
        v1[case] = dict(http=http, answer=answer, citations=cites, model=model)
    v2 = {o["case"]: dict(http=o["http"], answer=o["observed"], citations=o["citations"], model=o["model"])
          for o in json.load(open(ROOT / "evidence/acceptance.json"))["outcomes"] if o["case"] in CASES}
    rows = []
    for case in CASES:
        row = dict(case=case)
        for name, data in (("v1", v1[case]), ("v2", v2[case])):
            s = score(case, data["http"], data["answer"], data["citations"])
            row[name] = dict(**data, scores=s, passed=all(v for v in s.values() if v is not None))
        rows.append(row)
    return dict(
        note=("v1: per-run /runs/{id}/chat endpoint with the original prompt (baseline_v1.py, saved before C14). "
              "v2: thread endpoint with owner-bound resolution and the revised prompt (acceptance.py). "
              "Both used the labelled local fallback models because Bedrock Converse returned HTTP 400; "
              "they are not Bedrock evidence. Each dimension is scored independently."),
        cases=rows,
        totals={v: sum(r[v]["passed"] for r in rows) for v in ("v1", "v2")},
    )


def main():
    runs = {a: run_report(a) for a in ("A1", "A2")}
    verdict = {a: checks(a, runs[a]) for a in runs}
    comparison = prompt_comparison()
    (ROOT / "evidence/run-report.json").write_text(json.dumps(dict(runs=runs, checks=verdict), indent=2))
    (ROOT / "evidence/prompt-comparison.json").write_text(json.dumps(comparison, indent=2, default=list))
    for a, r in runs.items():
        print(f"{a}: {r['state']} total={r['total']} pending={r['pending']} running={r['running']} "
              f"success={r['successful']} failed={r['failed']} peak={r['measured_peak']}/{SLOTS} "
              f"checks={'ok' if all(verdict[a].values()) else verdict[a]}")
    for row in comparison["cases"]:
        print(row["case"], "v1", "pass" if row["v1"]["passed"] else "fail",
              "| v2", "pass" if row["v2"]["passed"] else "fail")
    ok = all(all(v.values()) for v in verdict.values())
    if "--check" in sys.argv and not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
