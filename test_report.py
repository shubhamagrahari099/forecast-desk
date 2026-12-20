import report


def test_saved_runs_meet_acceptance():
    for alias in ("A1", "A2"):
        r = report.run_report(alias)
        assert all(report.checks(alias, r).values()), alias


def test_peak_counts_overlap_not_reuse():
    spans = [(0, 1, "S1", "1", "success"), (1, 2, "S2", "1", "success"), (0.5, 1.5, "S3", "1", "success")]
    assert report.peak(spans) == 2


def test_prompt_comparison_scores_independently():
    rows = {r["case"]: r for r in report.prompt_comparison()["cases"]}
    assert rows["C11"]["v2"]["passed"] and not rows["C11"]["v1"]["scores"]["refusal"]
    assert rows["C10"]["v2"]["scores"]["access_denied"]
