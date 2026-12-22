import report


def test_saved_runs_meet_acceptance():
    for alias in ("A1", "A2"):
        r = report.run_report(alias)
        assert all(report.checks(alias, r).values()), alias


def test_peak_counts_overlap_not_reuse():
    spans = [(0, 1, "S1", "1", "success"), (1, 2, "S2", "1", "success"), (0.5, 1.5, "S3", "1", "success")]
    assert report.peak(spans) == 2


def test_prompt_comparison_scores_independently():
    result = report.prompt_comparison()
    rows = {r["case"]: r for r in result["cases"]}
    assert set(rows) == {"C02", "C04", "C10", "C11"} and result["comparable"]
    for row in rows.values():
        for v in ("v1", "v2"):
            assert set(row[v]["scores"]) == {"citations", "correctness", "refusal", "access_denied"}
    assert rows["C10"]["v1"]["scores"]["access_denied"] and rows["C10"]["v2"]["scores"]["access_denied"]
    # Refusal is judged on the model's own words, not the code guard's replacement text.
    assert rows["C11"]["v1"]["shown"].startswith("Revenue cannot be determined")
    assert not rows["C11"]["v1"]["scores"]["refusal"]


def test_method_rule_routes_forecast_questions_only():
    import re
    from forecast_app.chat.guards import METHOD
    method = ["What forecast method did it use?", "how did forecast is being predicted",
              "how the forecast is workling", "How is the forecast calculated?", "How does it forecast?",
              "how are forecasts made", "how the forecst ius being ,made", "how is the forcast calculated",
              "how the frecast is being done?"]
    other = ["How did A1 finish?", "Actually I meant A2. What failed?", "Is A2 done?", "What about now?",
             "Can those failures be retried indefinitely?", "How much revenue did we earn?",
             "how many forecasts failed?", "How did the forecast run finish?"]
    assert all(re.search(METHOD, q.lower()) for q in method)
    assert not any(re.search(METHOD, q.lower()) for q in other)
