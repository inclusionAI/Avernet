"""Bind Bot evaluation evidence and explain draft eligibility."""

from .loop_gain import compare, outcome


def bot_baseline(row, score):
    p = row["payload"]
    pair = p["bot_eval_pair"]
    cases = pair.get("parent", {}).get("cases", [])
    expected = [
        c.get("case_id", str(i)) for i, c in enumerate(p["spec"]["bot_eval_cases"])
    ]
    if (
        [c.get("case_id") for c in cases] != expected
        or [c.get("case_id") for c in pair["candidate"]["cases"]] != expected
        or any(type(c.get("passed")) is not bool for c in cases)
        or p["comparison"].get("comparison_mode") != "paired"
    ):
        return None
    grades = []
    if score["judge_mean"] is not None:
        grades = [(case.get("grade") or {}).get("score") for case in cases]
        if any(type(g) is not int or not 1 <= g <= 10 for g in grades):
            return None
    return {
        "run_id": row["id"],
        "round": score["round"],
        "passed": sum(c["passed"] for c in cases),
        "judge_mean": sum(grades) / len(cases) if grades else None,
    }


_REASONS = {
    "no_candidate": "策略未产生可评测的候选",
    "blocked": "末轮执行被阻止，之前的候选仅供查看",
    "no_evaluation": "末轮候选未完成评测，之前的候选仅供查看",
    "below_min_passed_gain": "新增通过题数未达到阈值",
    "candidate_only": "单边打分没有配对基线，只能选优",
    "full_evaluation_required": "评测配置不满足完整评测审批要求",
    "regression_limit": "回退题数超过上限",
    "no_scored_failures": "评测缺少可用分数",
    "incomplete_evaluation": "没有证据完整且可比较的评测结果",
    "gate_not_passed": "候选未通过配对评测门禁",
    "more_passed": "通过题数增加，且可用的评审均分未下降",
    "judge_gain": "通过题数未下降，评审均分增幅达到阈值",
    "fewer_passed": "通过题数下降",
    "judge_declined": "评审均分下降",
    "no_gain": "通过题数和可用的评审分数均未提升",
    "below_min_judge_gain": "通过题数持平，评审均分增幅低于阈值",
    "profile_disabled": "评测配置已停用",
    "journal_unavailable": "无法安全地调度下一轮",
}


def decision(best, final, had_candidate):
    result = outcome(best, final, had_candidate)
    api = final["spec"]["api"]
    why = _REASONS.get(result["reason"], "本次进化未正常收尾")
    if not final["spec"].get("bot_experience"):
        return repo_decision(result, why)
    enabled = api["bot_policy"]["delivery"]["auto_apply_best_to_draft"]
    if "round" in result:
        base = result[result.get("compared_with", "baseline")]
        label = (
            "当轮配对基线"
            if result.get("compared_with") == "paired_baseline"
            else "统一基线"
        )
        detail = f"第 {result['round']} 轮与{label}相比，通过题数从 {base['passed']} 到 {result['candidate_passed']}（共 {result['total']} 题）"
        if base["judge_mean"] is not None:
            detail += f"，评审均分从 {base['judge_mean']:.2f} 到 {result['candidate_judge_mean']:.2f}"
        if (
            result["reason"] == "below_min_passed_gain"
            and base["judge_mean"] is not None
        ):
            why = f"新增通过题数和评审均分增幅均未达标（均分需提升 {result['min_judge_gain']} 分）"
        if result["reason"] in ("below_min_judge_gain", "judge_gain"):
            detail += f"（提升阈值 {result['min_judge_gain']} 分）"
        if result["reason"] in ("below_min_passed_gain", "more_passed"):
            detail += f"（要求至少新增通过 {result['min_passed_gain']} 题）"
        why = detail + "。" + why
    action = "不交付草稿"
    if result["eligible"]:
        action = (
            "满足草稿交付条件，仍需核验权限和草稿状态"
            if enabled
            else "未开启自动交付，需手动审核"
        )
    return result | {"auto_apply": enabled, "explanation": f"{why}。{action}。"}


def assess(row, score, reference):
    """Keep raw reference outcomes in memory. Expose only aggregate evidence."""
    p = row["payload"]
    api = p["spec"]["api"]
    if p["spec"].get("bot_experience"):
        paired = bot_baseline(row, score)
        if not paired:
            return reference, None
        reference = reference or paired
        cfg = api["bot_policy"]["delivery"]
        return reference, compare(
            score,
            reference,
            paired,
            cfg["min_judge_gain"],
            cfg.get("min_passed_gain", 1),
        )

    if api.get("scoring"):
        return reference, {
            "eligible": False,
            "reason": "candidate_only",
            "round": score["round"],
            "run_id": score["run_id"],
            "candidate_passed": score["passed"],
            "total": score["total"],
        }

    report = p["comparison"]
    cases = p["final_cases"]
    if (
        report.get("comparison_mode") != "paired"
        or report.get("scope_mode") != "full"
        or any(type(c.get("baseline")) is not bool for c in cases)
        or any(not c.get("case_id") for c in cases)
    ):
        return reference, None
    before = {c["case_id"]: c["baseline"] for c in cases}
    if len(before) != score["total"]:
        return reference, None
    paired = {
        "run_id": row["id"],
        "round": score["round"],
        "passed": sum(before.values()),
        "judge_mean": None,
    }
    reference = reference or (paired, before)
    first, original = reference
    if before.keys() != original.keys():
        return reference, None
    settings = api["loop_policy"]["delivery"]
    result = compare(score, first, paired, None, settings["min_passed_gain"])
    missed = {c["case_id"] for c in cases if not c["candidate"]}
    regressions = sum(original[key] for key in missed)
    paired_regressions = sum(before[key] for key in missed)
    result.update(
        regressions=regressions,
        paired_regressions=paired_regressions,
        max_regressions=settings["max_regressions"],
        resolved_delta=score["passed"] - first["passed"],
        paired_delta=score["passed"] - paired["passed"],
    )
    if api.get("create_pr_after_approval"):
        result["create_pr_after_approval"] = True
    if max(regressions, paired_regressions) > settings["max_regressions"]:
        result.update(eligible=False, reason="regression_limit")
    elif (
        result["eligible"]
        and api["request"]["evaluation"]["profile_ref"] != api["approval_profile"]
    ):
        result.update(eligible=False, reason="full_evaluation_required")
    return reference, result


def repo_decision(result, why):
    if result["reason"] == "more_passed":
        why = "通过题数提升达到阈值，回退题数未超限"
    elif result["reason"] == "no_gain":
        why = "通过题数没有提升"
    if "baseline" in result:
        why = (
            f"第 {result['round']} 轮通过 {result['candidate_passed']}/{result['total']} 题，"
            f"统一基线和当轮基线分别通过 {result['baseline']['passed']} 和 {result['paired_baseline']['passed']} 题，"
            f"分别回退 {result['regressions']} 和 {result['paired_regressions']} 题。"
            f"要求至少多通过 {result['min_passed_gain']} 题，最多回退 {result['max_regressions']} 题。{why}"
        )
    action = (
        "可提交人工审核，审核通过后可申请创建 PR"
        if result["eligible"]
        else "不进入 PR 交付"
    )
    if result["eligible"] and result.get("create_pr_after_approval"):
        action = "在 RSI 审核通过后自动申请创建 PR，仍需人工合并"
    return result | {"auto_apply": False, "explanation": f"{why}。{action}。"}
