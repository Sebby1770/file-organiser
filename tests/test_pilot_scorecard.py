import json
import pytest
from scripts.pilot_scorecard import summarize


def test_unknown_outcomes_and_ineligible_teams_are_distinct():
    record = dict(
        team="private-team-a",
        independent=True,
        another_eligible_project=True,
        repeated_within_30_days=True,
        restore_passed=True,
        paid=True,
        refunded=False,
        price_usd=49,
        support_minutes=15,
        paired_minutes=[[20, 10], [10, 12]],
    )
    other = {
        **record,
        "team": "private-team-b",
        "another_eligible_project": False,
        "repeated_within_30_days": None,
        "refunded": True,
        "restore_passed": None,
        "paired_minutes": [],
    }
    result = summarize([record, other])
    assert result["repeated_in_30_days_among_eligible"] == {
        "yes": 1,
        "observed": 1,
        "unknown": 0,
    }
    assert result["verified_restore"]["unknown"] == 1
    assert result["confirmed_unrefunded_sales_usd"] == 49
    assert result["median_operator_time_reduction_percent"] == 15
    assert "private-team" not in json.dumps(result)
    with pytest.raises(ValueError):
        summarize([record, record])
    with pytest.raises(ValueError):
        summarize([{**record, "customer_filename": "private"}])
    with pytest.raises(ValueError):
        summarize([{**other, "repeated_within_30_days": True}])
