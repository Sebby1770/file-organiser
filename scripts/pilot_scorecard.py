"""Summarize opt-in studio pilot observations without exporting raw records."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import median


FIELDS = {
    "team",
    "independent",
    "another_eligible_project",
    "repeated_within_30_days",
    "restore_passed",
    "paid",
    "refunded",
    "price_usd",
    "support_minutes",
    "paired_minutes",
}
FLAGS = {
    "independent",
    "another_eligible_project",
    "repeated_within_30_days",
    "restore_passed",
    "paid",
    "refunded",
}


def nonnegative(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def summarize(teams):
    if not isinstance(teams, list) or not teams:
        raise ValueError("Supply one record per participating team.")
    seen = set()
    reductions = []
    for row in teams:
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise ValueError("Use exactly the fields in the pilot template.")
        key = row["team"]
        if not isinstance(key, str) or not key.strip() or key in seen:
            raise ValueError("Each team needs a distinct study code.")
        seen.add(key)
        if any(row[k] is not None and type(row[k]) is not bool for k in FLAGS):
            raise ValueError("Use true, false or null for yes/no observations.")
        if (
            row["repeated_within_30_days"] is True
            and row["another_eligible_project"] is not True
        ):
            raise ValueError("A repeat requires an eligible project.")
        if row["refunded"] is True and row["paid"] is not True:
            raise ValueError("A refund requires a payment.")
        if any(
            row[k] is not None and not nonnegative(row[k])
            for k in ("price_usd", "support_minutes")
        ):
            raise ValueError(
                "Price and support minutes must be nonnegative numbers or null."
            )
        if row["paid"] is True and not row["price_usd"]:
            raise ValueError("Record the price for every sale.")
        if not isinstance(row["paired_minutes"], list):
            raise ValueError("Use a list of paired operator timings.")
        for pair in row["paired_minutes"]:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not all(nonnegative(x) for x in pair)
                or not pair[0]
            ):
                raise ValueError(
                    "A timing needs positive baseline minutes and nonnegative product minutes."
                )
            reductions.append(100 * (1 - pair[1] / pair[0]))

    def metric(key, rows):
        return {
            "yes": sum(row[key] is True for row in rows),
            "observed": sum(row[key] is not None for row in rows),
            "unknown": sum(row[key] is None for row in rows),
        }

    eligible = [r for r in teams if r["another_eligible_project"] is True]
    paid = [r for r in teams if r["paid"] is True]
    support = [r["support_minutes"] for r in teams if r["support_minutes"] is not None]
    return {
        "teams": len(teams),
        "first_project_independent": metric("independent", teams),
        "eligible_again": metric("another_eligible_project", teams),
        "repeated_in_30_days_among_eligible": metric(
            "repeated_within_30_days", eligible
        ),
        "verified_restore": metric("restore_passed", teams),
        "paid": metric("paid", teams),
        "refunds_among_buyers": metric("refunded", paid),
        "confirmed_unrefunded_sales_usd": round(
            sum(r["price_usd"] for r in paid if r["refunded"] is False), 2
        ),
        "timing_pairs": len(reductions),
        "median_operator_time_reduction_percent": round(median(reductions), 2)
        if reductions
        else None,
        "observed_support_minutes": sum(support),
        "teams_with_support_timing": len(support),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    args = parser.parse_args()
    try:
        print(
            json.dumps(
                summarize(json.loads(args.records.read_text(encoding="utf-8"))),
                indent=2,
            )
        )
    except (ValueError, OSError) as error:
        parser.error(str(error))
