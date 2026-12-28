"""Owner-selected, immutable evidence from earlier evaluations of this Bot."""

import re
import time

from avernet_genome.patch_models import GenomePatch

from ..experience_exporter import _project
from .bot_workspace import LEGACY_TARGET
from .objects import digest, encode, require, segment
from .protocols import Failure

CAPABILITY = "experience.candidates@1"


def options(args):
    enabled = args.get("include_candidates", False)
    require(
        type(enabled) is bool and (enabled or "candidate_history" not in args),
        "invalid_candidate_history",
    )
    if not enabled:
        return None
    config = args.get("candidate_history", {})
    require(
        isinstance(config, dict)
        and config.keys() <= {"days", "limit", "selection", "candidate_ids"},
        "invalid_candidate_history",
    )
    days, limit = config.get("days", 30), config.get("limit", 5)
    mode, ids = (
        config.get("selection", "best_and_recent"),
        config.get("candidate_ids", []),
    )
    require(
        type(days) is int
        and 1 <= days <= 90
        and type(limit) is int
        and 1 <= limit <= 10
        and mode in ("best_and_recent", "best", "recent", "explicit")
        and isinstance(ids, list)
        and len(ids) <= limit
        and all(
            isinstance(i, str) and re.fullmatch("cand_[0-9a-f]{32}", i) for i in ids
        )
        and len(set(ids)) == len(ids)
        and bool(ids) == (mode == "explicit"),
        "invalid_candidate_history",
    )
    return dict(days=days, limit=limit, selection=mode, candidate_ids=ids)


def _eligible(ctx, spec, cutoff):
    from .selection import _score

    source = spec["bot_experience"]
    scope = ctx.cfg.scopes["bot"]
    seen = set()
    for page in range(1, 11):
        total, rows = ctx.journal.page(scope, page, 100)
        for row in rows:
            if row["created"] < cutoff:
                return
            if row["scope"] != scope or not ctx.owned(row) or row["id"] in seen:
                continue
            seen.add(row["id"])
            old = row["payload"]["spec"]
            bot = old.get("bot_experience")
            if (
                not bot
                or not bot.get("draft_only")
                or any(
                    bot.get(k) != source.get(k)
                    for k in ("owner_id", "actor_id", "entity_id", "bot_id", "bot_type")
                )
            ):
                continue
            if set(bot.get("allowed_genes") or [LEGACY_TARGET]) != set(
                source.get("allowed_genes") or [LEGACY_TARGET]
            ):
                continue
            if not old.get("conditions_sha256") or old["conditions_sha256"] != spec.get(
                "conditions_sha256"
            ):
                continue
            score = _score(row)
            if score and score["candidate_revision"]:
                yield score, row
        if not rows or page * 100 >= total:
            return


def _record(ctx, score, row):
    p = row["payload"]
    spec = p["spec"]
    raw = ctx.registry.read(
        "rsi/runs/" + segment(row["id"]) + "/output/candidate/genome_patch.json"
    )
    require(
        raw
        and len(raw) <= 2 * 1024 * 1024
        and "sha256:" + digest(raw) == p["candidate"]["patch_sha256"],
        "candidate_history_changed",
        Failure.CONFLICT,
    )
    patch = GenomePatch.model_validate_json(raw)
    rules = tuple(spec["bot_experience"].get("allowed_genes") or [LEGACY_TARGET])
    require(
        patch.base == p["parent_revision"] and 1 <= len(patch.ops) <= 32,
        "candidate_history_changed",
        Failure.CONFLICT,
    )
    changes = []
    for op in patch.ops:
        require(
            op.op == "file.edit" and ctx.bots.include_document(op.target, rules),
            "candidate_history_changed",
            Failure.CONFLICT,
        )
        # No rationale, prior user messages, judge transcripts or answers.
        diff = "\n".join(e.diff for e in op.edits if e.kind == "diff")
        changes.append({"path": op.target, **_project({"diff": diff}, ("diff",))})
    cases = p["bot_eval_pair"]["candidate"]["cases"]
    return score | {
        "parent_revision": patch.base,
        "changes": changes,
        "failed_cases": [i for i, case in enumerate(cases, 1) if not case["passed"]],
        "delivery_status": (p.get("delivery") or {}).get("status"),
        **_project(spec.get("params", {}), ("goal",)),
    }


def bind(ctx, spec, config):
    from .selection import _rank

    candidates = list(_eligible(ctx, spec, time.time() - config["days"] * 86400))
    mode = config["selection"]
    if mode == "explicit":
        by_id = {score["candidate_id"]: (score, row) for score, row in candidates}
        require(
            all(cid in by_id for cid in config["candidate_ids"]),
            "candidate_history_unavailable",
            Failure.MISSING,
        )
        candidates = [by_id[cid] for cid in config["candidate_ids"]]
    elif mode == "best":
        candidates.sort(key=lambda pair: _rank(pair[0]), reverse=True)
    elif mode == "best_and_recent" and candidates:
        best = max(range(len(candidates)), key=lambda i: _rank(candidates[i][0]))
        candidates.insert(0, candidates.pop(best))
    records = [_record(ctx, *item) for item in candidates[: config["limit"]]]
    sha = digest(encode(records))
    ctx.objects.write(f"candidate-history/{sha}.json", records, immutable=True)
    return sha
