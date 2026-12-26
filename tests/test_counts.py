import pytest

from forecast_app.chat import guards


@pytest.mark.parametrize("answer", [
    "1 successful, 999 failed.",
    "999 failures and 1 success.",
    "Successful: 1, Failed: 999",
    "**Successes:** 1 | **Failures:** 999",
    "1 forecast succeeded and 999 forecasts failed.",
    "1 out of 1,000 tasks succeeded, 999 failed.",
    "999 successful and 999 failed.",
    "999 successful, 1 failed. Actually 1 succeeded.",
])
@pytest.mark.parametrize("kind", ["status", "failure", "other"])
def test_reversed_or_conflicting_counts_are_rejected(answer, kind):
    info = dict(success=999, failed=1, total=1000, errors=[{"sid": "S0005"}])
    reply = dict(answer=answer + " S0005", citations=[])
    assert guards.rejection(reply, info, {}, "Was it 1 or 999?", [], kind) == "numbers"


@pytest.mark.parametrize("answer", [
    "999 successful, 1 failed.",
    "1 failure and 999 successes.",
    "Successful: 999, Failed: 1",
    "**Successes:** 999 | **Failures:** 1",
    "999 forecasts succeeded and 1 forecast failed.",
    "999 out of 1,000 tasks succeeded, 1 failed.",
    "999 successful. S0005 failed after 3 attempts.",
])
def test_correct_count_labels_are_accepted(answer):
    info = dict(success=999, failed=1, total=1000, errors=[{"sid": "S0005", "attempts": 3}])
    assert guards.numbers_ok(answer, info, {}, "Status?", "status")


def test_clean_run_zero_failures():
    info = dict(success=1000, failed=0, total=1000)
    assert guards.numbers_ok("1,000 successful, 0 failed", info, {}, "", "status")
    assert not guards.numbers_ok("0 successful, 1,000 failed", info, {}, "", "status")


def test_status_cannot_use_unrelated_number_as_success_evidence():
    info = dict(success=999, failed=1)
    assert not guards.numbers_ok("1 failed. Reference 999.", info, {}, "", "status")
    assert guards.numbers_ok("999", info, {}, "", "status")
