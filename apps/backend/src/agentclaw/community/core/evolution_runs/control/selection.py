"""Select a candidate from the durable, bounded chain without moving its evidence."""

from .rounds import is_loop
from .submissions import candidate_id


def _score(row):
    p = row["payload"]
    spec = p["spec"]
    ref = p.get("feedback") or {}
    cid = candidate_id(row)
    if (
        row["state"] != "completed"
        or not cid
        or ref.get("evaluation_id") != row["id"]
        or not ref.get("sha256")
    ):
        return None
    verdict = (p.get("gate") or {}).get("verdict")
    pair = p.get("bot_eval_pair")
    total = len(spec.get("bot_eval_cases") or []) or spec["api"].get("evaluation_total")
    if not total:
        return None
    if not spec["api"].get("scoring"):
        report = p.get("comparison") or {}
        if (
            verdict not in ("PASS", "FAIL")
            or not report.get("comparable")
            or report.get("conditions_sha256") != spec.get("conditions_sha256")
            or report.get("scheduled") != total
            or report.get("scored") != total
            or report.get("unknown_count") != 0
            or report.get("policy_violations") != 0
        ):
            return None
    grades = []
    if spec.get("bot_experience"):
        if (
            not pair
            or p.get("parent_revision") != spec["bot_experience"]["revision_ref"]
        ):
            return None
        cases = pair["candidate"]["cases"]
        outcomes = [case["passed"] for case in cases]
        if spec.get("bot_plan", {}).get("rule", {}).get("kind") == "llm_judge":
            grades = [(case.get("grade") or {}).get("score") for case in cases]
            if any(type(g) is not int or not 1 <= g <= 10 for g in grades):
                return None
    else:
        outcomes = [c["candidate"] for c in p.get("scores", p.get("final_cases", []))]
    if len(outcomes) != total or any(type(v) is not bool for v in outcomes):
        return None
    return {
        "run_id": row["id"],
        "evaluation_id": row["id"],
        "candidate_id": cid,
        "round": p["round_index"],
        "passed": sum(outcomes),
        "total": total,
        "gate": verdict,
        "judge_mean": sum(grades) / total if grades else None,
        "candidate_revision": p.get("candidate_revision"),
    }


def _rank(item):
    # A higher headline score cannot displace a passing paired candidate.
    return (
        item["gate"] == "PASS",
        item["passed"],
        item["judge_mean"] or 0,
        -item["round"],
    )


def _identity(row):
    p = row["payload"]
    s = p["spec"]
    api = s["api"]
    return (
        row["scope"],
        p.get("loop_key"),
        p.get("loop_root_run_id", row["id"]),
        s["max_rounds"],
        s.get("strategy_ref"),
        s.get("plugin_sha256"),
        s.get("conditions_sha256"),
        api.get("owner"),
        api.get("tenant"),
        api.get("environment"),
        api.get("release_id"),
        s.get("bot_experience"),
        s.get("repo_pins"),
        api.get("baseline"),
        api.get("scoring"),
        api["request"].get("target"),
        api["request"].get("evaluation"),
    )


def selection(row, lookup):
    """Read only authorized linked runs. Never rank forks, retries or partial chains."""
    p = row["payload"]
    if not is_loop(p):
        return {}
    empty = {"best_candidate": None, "selection_final": False}
    root = p.get("loop_root_run_id", row["id"])
    rid = root
    limit = p["spec"]["max_rounds"]
    if not p.get("loop_key") or not 2 <= limit <= 10:
        return empty
    seen = set()
    best = previous = release = None
    identity = _identity(row)
    for index in range(1, limit + 1):
        current = row if rid == row["id"] else lookup(rid)
        if (
            not current
            or not is_loop(current["payload"])
            or _identity(current) != identity
        ):
            return empty
        payload = current["payload"]
        if (
            current["id"] != rid
            or rid in seen
            or payload.get("round_index") != index
            or payload.get("parent_run_id") != previous
            or payload.get("prior_evaluation_run_id") != previous
        ):
            return empty
        seen.add(rid)
        score = _score(current)
        if score:
            pair = payload.get("bot_eval_pair")
            if pair:
                pin = (pair["publish_id"], pair["version"])
                if release is not None and pin != release:
                    return empty
                release = pin
            if not best or _rank(score) > _rank(best):
                best = score
        previous, rid = rid, payload.get("next_round_run_id")
        if not rid:
            if row["id"] not in seen:
                return empty
            return {
                "best_candidate": best,
                "selection_final": current["state"] == "completed"
                and payload.get("loop_status", "").startswith("stopped:"),
            }
        if (
            current["state"] != "completed"
            or payload.get("loop_status") != "continued_next_round"
        ):
            return empty
    return empty


def selected(result, rid):
    return (
        result.get("selection_final")
        and (result.get("best_candidate") or {}).get("run_id") == rid
    )
