"""Owner-scoped projections of mounted tasks and immutable personal configurations."""

from . import selection, task_config, views
from .objects import digest, encode, now, page, require, segment
from .protocols import Failure, Rejected

READS = {"tasks", "task", "compare_tasks", "presets", "preset_versions"}
WRITES = {"preset_create", "preset_save"}


def _history(ctx):
    # One immutable object is the entire version. A failed response can be
    # replayed even if the version landed before the idempotency receipt.
    histories = {}
    for record in ctx.objects.list("task-configs"):
        if ctx.bot_only and record["config"]["target"]["type"] != "bot":
            continue
        histories.setdefault(record["preset_id"], []).append(record)
    for versions in histories.values():
        versions.sort(key=lambda v: v["version"], reverse=True)
    return histories


def presets(ctx, op, ids, q, body, etag, seed):
    histories = _history(ctx)
    if op == "presets":
        latest = sorted(
            (v[0] for v in histories.values()),
            key=lambda v: v["created_at"],
            reverse=True,
        )
        return page(latest, q)
    pid = ids.get("pid")
    if pid:
        require(pid in histories, "resource_not_found", Failure.MISSING)
        if op == "preset_versions":
            return page(histories[pid], q)
    require(
        set(body) == {"name", "config"} and isinstance(body["config"], dict),
        "invalid_preset",
    )
    name = body["name"]
    require(isinstance(name, str) and 0 < len(name.strip()) <= 100, "invalid_name")
    require(len(encode(body)) <= 65536 and views.public(body) == body, "invalid_preset")
    version_id = digest(encode([seed, body, etag]))
    key = "task-configs/" + version_id
    saved = ctx.objects.read(key, True)
    if saved:
        return saved
    config = task_config.preview(ctx, body["config"])
    previous = histories[pid][0] if pid else None
    if previous:
        require(previous["etag"] == etag, "preset_changed", Failure.CONFLICT)
        require(
            previous["config"]["target"]["type"] == config["target"]["type"],
            "invalid_task_type",
        )
    else:
        require(not etag, "invalid_preset")
    return ctx.objects.write(
        key,
        {
            "preset_id": pid or "cfg_" + version_id[:32],
            "version": previous["version"] + 1 if previous else 1,
            "name": name.strip(),
            "config": config,
            "created_at": now(),
            "etag": version_id,
        },
        immutable=True,
    )


def _chain(root, lookup):
    rows = [root]
    while rid := rows[-1]["payload"].get("next_round_run_id"):
        require(len(rows) < 10, "invalid_task_chain", Failure.CONFLICT)
        child = lookup(rid)
        require(
            child
            and child["payload"].get("loop_root_run_id") == root["id"]
            and child["payload"].get("parent_run_id") == rows[-1]["id"]
            and child["payload"].get("round_index") == len(rows) + 1
            and not child["payload"]["spec"]["api"].get("parent_run_id"),
            "incomplete_task_chain",
            Failure.CONFLICT,
        )
        rows.append(child)
    return rows


def _root(ctx, tid):
    row = ctx.row(segment(tid))
    p = row["payload"]
    require(
        not p.get("parent_run_id") and not p["spec"]["api"].get("parent_run_id"),
        "resource_not_found",
        Failure.MISSING,
    )
    return row


def _project(ctx, rows, detail=False):
    root, last = rows[0], rows[-1]
    spec = root["payload"]["spec"]
    linked = {r["id"]: r for r in rows}
    summary = views.summary(ctx, last, linked.get)
    winner = summary.get("best_candidate")
    target = spec["api"]["request"]["target"]
    summary.update(
        task_id=root["id"],
        started_at=views.iso(root["created"]),
        bot_id=target.get("bot_id"),
        max_rounds=spec.get("max_rounds", 1),
        version=(target.get("repos") or [{}])[0].get("ref"),
        reusable=bool(spec["api"].get("task_config")),
        draft_only=(spec.get("bot_experience") or {}).get("draft_only") is True,
    )
    # Legacy standalone runs have no loop selection. They can still have
    # a manual review or an external worker receipt.
    selected = root if len(rows) == 1 and "selection_final" not in summary else None
    if winner and summary.get("selection_final"):
        selected = linked[winner["run_id"]]
        summary["review_status"] = views.summary(ctx, selected, linked.get)[
            "review_status"
        ]
    if selected is not None:
        receipt = views.query_run(ctx, "delivery", {}, {}, selected)
        summary["delivery_status"] = receipt["status"]
        if detail:
            summary["delivery"] = receipt["delivery"]
            summary["review"] = receipt["review"]
    if detail:
        summary["rounds"] = [
            views.summary(ctx, row, linked.get) | {"score": selection._score(row)}
            for row in rows
        ]
        summary["config"] = spec["api"].get("task_config")
    return summary


def _conditions(rows):
    # Compare the actual frozen inputs, never just user-visible aliases like dev.
    spec = rows[0]["payload"]["spec"]
    api = spec["api"]
    exp = spec.get("bot_experience") or {}
    dataset = api.get("dataset") or {}
    pins = spec.get("repo_pins") or []
    return {
        "target": (
            exp.get("bot_id"),
            exp.get("entity_id"),
            exp.get("revision_ref"),
            sorted(pins),
        ),
        "scope": sorted(spec.get("repo_allowlist") or exp.get("allowed_genes") or []),
        "dataset": (dataset.get("version_id"), dataset.get("index_sha256")),
        "evaluation": (
            spec.get("conditions_sha256"),
            spec.get("evaluator_ref"),
            api.get("evaluation_total"),
            spec.get("bot_eval_cases"),
            spec.get("bot_plan"),
            api.get("scoring"),
            api["request"].get("evaluation"),
            api.get("baseline"),
        ),
        "inputs": (
            api.get("inputs"),
            api.get("feedback"),
            api.get("candidate_history"),
            api.get("experience_version"),
            exp.get("include_sessions"),
            exp.get("include_feedback"),
        ),
        "budget": (
            spec.get("max_rounds"),
            api.get("loop_policy"),
            api.get("bot_policy"),
        ),
    }


def compare(ctx, q):
    ids = q.get("ids", "").split(",")
    require(2 <= len(ids) <= 10 and len(set(ids)) == len(ids), "invalid_comparison")
    entries, reasons = [], set()
    first = None
    for tid in ids:
        rows = _chain(_root(ctx, tid), ctx.row)
        task = _project(ctx, rows)
        if (
            len(rows) == 1
            and "selection_final" not in task
            and rows[0]["payload"]["spec"]["api"].get("mode") == "strategy_and_eval"
        ):
            # This is a comparison score, not a new authorization for delivery.
            score = selection._score(rows[0])
            if score:
                task.update(best_candidate=score, selection_final=True)
        score = task.get("best_candidate")
        conditions = _conditions(rows)
        first = first or conditions
        reasons.update(k for k in first if first[k] != conditions[k])
        if not score or not task.get("selection_final"):
            reasons.add("incomplete")
        if not conditions["evaluation"][0] or not (
            conditions["target"][2] or conditions["target"][3]
        ):
            reasons.add("unverified")
        if any(conditions["inputs"][3:]):
            reasons.add("live_inputs")
        entries.append(task | {"trend": [selection._score(r) for r in rows]})
    if not reasons:
        for entry in entries:
            entry["passed_delta"] = (
                entry["best_candidate"]["passed"]
                - entries[0]["best_candidate"]["passed"]
            )
    return {"items": entries, "comparable": not reasons, "differences": sorted(reasons)}


def dispatch(ctx, op, ids, q, body, etag, seed):
    if op in WRITES or op in ("presets", "preset_versions"):
        return presets(ctx, op, ids, q, body, etag, seed)
    if op == "task":
        return _project(ctx, _chain(_root(ctx, ids["tid"]), ctx.row), True)
    if op == "compare_tasks":
        return compare(ctx, q)
    visible = {r["id"]: r for r in ctx.rows()}
    roots = [
        r
        for r in visible.values()
        if not r["payload"].get("parent_run_id")
        and not r["payload"]["spec"]["api"].get("parent_run_id")
    ]
    groups = []
    incomplete = 0
    for root in roots:
        try:
            group = _chain(root, visible.get)
        except Rejected as exc:
            # A missing or inaccessible child must neither expose a partial
            # winner nor prevent the owner from managing unrelated tasks.
            if exc.code not in {"invalid_task_chain", "incomplete_task_chain"}:
                raise
            incomplete += 1
            continue
        kind = root["payload"]["spec"]["api"]["request"]["target"]["kind"]
        if (
            q.get("kind", kind) == kind
            and q.get("status", group[-1]["state"]) == group[-1]["state"]
        ):
            groups.append(group)
    result = page(groups, q)
    result["incomplete_chains"] = incomplete
    result["items"] = [_project(ctx, group) for group in result["items"]]
    result["capabilities"] = {
        "experiments": [] if ctx.bot_only else sorted(ctx.cfg.experiment_templates),
        "operator": not ctx.bot_only,
        "publisher": not ctx.bot_only and ctx.actor.owner in ctx.cfg.publishers,
        "pr_delivery": not ctx.bot_only and ctx.cfg.pr_delivery,
    }
    return result
