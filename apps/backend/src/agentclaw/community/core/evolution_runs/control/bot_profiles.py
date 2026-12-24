"""Owner-scoped approval of immutable Bot evaluation conditions."""

import json

from . import bot_catalog
from .objects import digest, encode, now, page, require, segment
from .protocols import Failure

READS = {"bot_profiles_list", "bot_profiles_show"}
WRITES = {"bot_profiles_create", "bot_profiles_transition"}
TRANSITIONS = {
    "draft": {"active", "disabled"},
    "active": {"approved", "disabled"},
    "approved": {"disabled"},
    "disabled": {"active"},
}
ROOT = "bot-profiles/"


def _key(sha):
    return ROOT + segment("bp_" + sha)


def _identity(spec):
    # The host computes this from the same versioned inputs used for scoring.
    config = spec["api"]["request"]["evaluation"]
    plan = spec.get("bot_plan")
    if plan:
        identity = bot_catalog.pinned({"profile_ref": bot_catalog.PROFILE}, plan)
        require(
            all(config.get(k) == v for k, v in identity.items()),
            "evaluation_profile_changed",
            Failure.CONFLICT,
        )
        return identity
    return {"profile_ref": config["profile_ref"], "cases": spec["bot_eval_cases"]}


def lookup(ctx, spec):
    return _checked(
        ctx.objects.read(_key(spec["conditions_sha256"]), optional=True), spec
    )


def disabled_at_execution(store, spec):
    """Use the submitted identity, never a worker's own identity or a caller-supplied path."""
    api = spec["api"]
    root = (
        f"rsi/registry/{segment(api['environment'])}/control/"
        f"{segment(api['tenant'])}/{segment(api['owner'])}/"
    )
    raw = store.read_bytes(root + _key(spec["conditions_sha256"]))
    if raw is None:
        return False
    record = _checked(json.loads(raw), spec)
    return record["status"] == "disabled"


def _checked(record, spec):
    sha = spec["conditions_sha256"]
    if record is not None:
        require(
            record["profile_id"] == "bp_" + sha
            and record["conditions_sha256"] == sha
            and record["evaluation"] == _identity(spec)
            and record["status"] in TRANSITIONS,
            "evaluation_profile_changed",
            Failure.CONFLICT,
        )
    return record


def approved(ctx, spec):
    record = lookup(ctx, spec)
    return bool(record and record["status"] == "approved")


def resolve(ctx, config):
    """Expand a profile shorthand before freezing the concrete input versions."""
    if not str(config.get("profile_ref", "")).startswith("bp_"):
        return config
    require(set(config) <= {"profile_ref", "mode", "timeout_s"})
    record = ctx.objects.read(ROOT + segment(config["profile_ref"]))
    require(
        record["status"] in ("active", "approved"),
        "profile_not_active",
        Failure.CONFLICT,
    )
    return config | record["evaluation"]


def check_submission(ctx, spec):
    record = lookup(ctx, spec)
    require(
        not record or record["status"] != "disabled",
        "profile_disabled",
        Failure.CONFLICT,
    )


def _definition(ctx, body):
    if set(body) == {"evaluation_id"}:
        row = ctx.row(segment(body["evaluation_id"]))
        spec = row["payload"]["spec"]
        require(
            row["state"] == "completed"
            and spec.get("bot_experience")
            and spec.get("bot_eval_cases"),
            "expected_bot_evaluation",
        )
    else:
        from .submissions import evaluation

        require(set(body) == {"evaluation"} and isinstance(body["evaluation"], dict))
        config = body["evaluation"]
        spec = evaluation(config, "bot", ctx.cfg, ctx)
        if spec.get("bot_plan"):
            config = bot_catalog.pinned(config, spec["bot_plan"])
        spec["api"] = {"request": {"evaluation": config}}
    bot_catalog.verified_cases(spec)
    return spec


def dispatch(ctx, op, ids, query, body, etag, seed):
    objects = ctx.objects
    if op == "bot_profiles_list":
        return page(
            [
                _summary(p)
                for p in objects.list(ROOT.rstrip("/"))
                if query.get("status", p["status"]) == p["status"]
            ],
            query,
        )
    if op == "bot_profiles_create":
        spec = _definition(ctx, body)
        sha = spec["conditions_sha256"]
        key = _key(sha)
        require(
            not objects.read(key, optional=True), "profile_exists", Failure.CONFLICT
        )
        record = {
            "profile_id": "bp_" + sha,
            "conditions_sha256": sha,
            "evaluation": _identity(spec),
            "status": "draft",
        }
    else:
        key = ROOT + segment(ids["profile_id"])
        record = objects.read(key)
        if op == "bot_profiles_show":
            return record
        require(etag == record["etag"], "version_conflict", Failure.STALE)
        require(
            set(body) == {"status", "reason"}
            and isinstance(body["reason"], str)
            and 0 < len(body["reason"].strip()) <= 512,
            "invalid_transition",
        )
        require(
            isinstance(body["status"], str)
            and body["status"] in TRANSITIONS[record["status"]],
            "invalid_transition",
            Failure.CONFLICT,
        )
        record.update(status=body["status"], reason=body["reason"].strip())
    record.update(
        operator=ctx.actor.owner,
        updated_at=now(),
        etag=digest(encode([seed, record.get("etag"), record["status"]])),
    )
    return objects.write(key, record)


def _summary(record):
    return {k: v for k, v in record.items() if k != "evaluation"}
