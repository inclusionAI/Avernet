"""Compare verified RSI candidates with the same baseline across a loop."""

from decimal import Decimal


def _gain(score, base, threshold, min_passed_gain):
    passed_delta = score["passed"] - base["passed"]
    if passed_delta < 0:
        return False, "fewer_passed"
    judge_delta = 0
    if base["judge_mean"] is not None:
        # Judge marks are integers. Compare totals so 8.2 -> 8.7 meets 0.5 exactly.
        total = score["total"]
        judge_delta = round(score["judge_mean"] * total) - round(
            base["judge_mean"] * total
        )
        if judge_delta < 0:
            return False, "judge_declined"
    if passed_delta >= min_passed_gain:
        return True, "more_passed"
    if judge_delta > 0 and judge_delta >= Decimal(str(threshold)) * score["total"]:
        return True, "judge_gain"
    if passed_delta > 0:
        return False, "below_min_passed_gain"
    return False, "below_min_judge_gain" if judge_delta > 0 else "no_gain"


def compare(score, reference, paired, threshold, min_passed_gain=1):
    result = {
        "round": score["round"],
        "run_id": score["run_id"],
        "candidate_passed": score["passed"],
        "candidate_judge_mean": score["judge_mean"],
        "total": score["total"],
        "min_passed_gain": min_passed_gain,
        **({"min_judge_gain": threshold} if threshold is not None else {}),
        "baseline": reference,
        "paired_baseline": paired,
    }
    if score["gate"] != "PASS":
        return result | {"eligible": False, "reason": "gate_not_passed"}
    # Reuse the first complete baseline for ranking without weakening this
    # round's own paired evidence when the live baseline varies.
    eligible, reason = _gain(score, reference, threshold, min_passed_gain)
    if not eligible:
        return result | {
            "eligible": False,
            "reason": reason,
            "compared_with": "baseline",
        }
    if paired != reference:
        ok, paired_reason = _gain(score, paired, threshold, min_passed_gain)
        if not ok:
            return result | {
                "eligible": False,
                "reason": paired_reason,
                "compared_with": "paired_baseline",
            }
    return result | {"eligible": True, "reason": reason}


def outcome(best, final, had_candidate):
    if final.get("loop_status") not in (
        None,
        "stopped:all_passed",
        "stopped:max_rounds_reached",
        "stopped:consecutive_no_change",
    ):
        return {
            "eligible": False,
            "reason": final["loop_status"].removeprefix("stopped:"),
        }
    if best is None:
        reason = "incomplete_evaluation" if had_candidate else "no_candidate"
        return {"eligible": False, "reason": reason}
    return best
