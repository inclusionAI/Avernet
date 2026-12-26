"""Owner-scoped approval of immutable Bot evaluation conditions."""

import json
from dataclasses import replace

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


def _profile_digest(spec):
    # Keep comparison fingerprints stable. Keyword case hashes alone do not
    # identify the profile under which the owner approved those cases.
    sha = spec["conditions_sha256"]
    if spec.get("bot_plan"):
        return sha
    return digest(
        encode([sha, _identity(spec)["profile_ref"], spec.get("evaluator_ref")])
    )


def _lookup(spec, read):
    sha = spec["conditions_sha256"]
    key = _profile_digest(spec)
    record = read(_key(key))
    if record is None and key != sha:
        # Older keyword records were indexed by case hash. They belong
        # exclusively to the exact alias recorded at registration.
        key = sha
        record = read(_key(key))
        if record is not None:
            legacy = record.get("evaluation")
            require(
                isinstance(legacy, dict) and legacy.get("profile_ref"),
                "evaluation_profile_changed",
                Failure.CONFLICT,
            )
            if legacy["profile_ref"] != _identity(spec)["profile_ref"]:
                return None
    if record is not None:
        require(
            record.get("profile_id") == "bp_" + key
            and record.get("conditions_sha256") == sha
            and record.get("evaluation") == _identity(spec)
            and record.get("status") in TRANSITIONS,
            "evaluation_profile_changed",
            Failure.CONFLICT,
        )
    return record


def profile_context(ctx, ref):
    """A host may expose exact approved registered conditions, never a whole user's catalog."""
    require(isinstance(ref, str), "invalid_reference")
    if not ref.startswith("bp_"):
        return ctx
    publisher = ctx.cfg.shared_bot_profiles.get(ref)
    if publisher is None or publisher == ctx.actor.owner:
        return ctx
    require(publisher in ctx.cfg.publishers, "profile_not_active", Failure.CONFLICT)
    other = replace(ctx, actor=replace(ctx.actor, owner=publisher))
    record = other.objects.read(ROOT + segment(ref))
    require(
        record["profile_id"] == ref
        and record["status"] == "approved"
        and record["evaluation"]["profile_ref"] == bot_catalog.PROFILE,
        "profile_not_active",
        Failure.CONFLICT,
    )
    return other


def replay_evaluation(ctx, spec):
    """Rebind a shared alias in its original catalog, even for a failed fork."""
    api = spec["api"]
    publisher = api.get("profile_publisher")
    if not publisher and not api.get("owner_profile"):
        return api["request"]["evaluation"]
    ref = "bp_" + _profile_digest(spec)
    if publisher:
        require(
            api.get("shared_profile_ref", ref) == ref
            and ctx.cfg.shared_bot_profiles.get(ref) == publisher
            and publisher in ctx.cfg.publishers,
            "profile_not_active",
            Failure.CONFLICT,
        )
    return {"profile_ref": ref, "timeout_s": spec["eval_timeout_s"]}


def lookup(ctx, spec):
    publisher = spec["api"].get("profile_publisher")
    if publisher:
        ref = "bp_" + _profile_digest(spec)
        if (
            ctx.cfg.shared_bot_profiles.get(ref) != publisher
            or publisher not in ctx.cfg.publishers
        ):
            # Retain the historical run view without granting delivery after revocation.
            return None
        ctx = replace(ctx, actor=replace(ctx.actor, owner=publisher))
    return _lookup(spec, lambda key: ctx.objects.read(key, optional=True))


def disabled_at_execution(store, spec):
    """Use the submitted identity, never a worker's own identity or a caller-supplied path."""
    api = spec["api"]
    publisher = api.get("profile_publisher")
    root = (
        f"rsi/registry/{segment(api['environment'])}/control/"
        f"{segment(api['tenant'])}/{segment(publisher or api['owner'])}/"
    )

    def read(key):
        raw = store.read_bytes(root + key)
        return json.loads(raw) if raw is not None else None

    record = _lookup(spec, read)
    if publisher:
        return not record or record["status"] != "approved"
    return bool(record and record["status"] == "disabled")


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
    if spec["api"].get("profile_publisher"):
        require(
            record and record["status"] == "approved",
            "profile_not_active",
            Failure.CONFLICT,
        )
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
        available = {p["profile_id"]: p for p in objects.list(ROOT.rstrip("/"))}
        for ref, owner in ctx.cfg.shared_bot_profiles.items():
            if (
                owner == ctx.actor.owner
                or owner not in ctx.cfg.publishers
                or not ref.startswith("bp_")
            ):
                continue
            other = replace(ctx, actor=replace(ctx.actor, owner=owner))
            p = other.objects.read(ROOT + segment(ref), optional=True)
            if (
                p
                and p["profile_id"] == ref
                and p["status"] == "approved"
                and p["evaluation"]["profile_ref"] == bot_catalog.PROFILE
            ):
                available[ref] = p
        return page(
            [
                _summary(p)
                for p in available.values()
                if query.get("status", p["status"]) == p["status"]
            ],
            query,
        )
    if op == "bot_profiles_create":
        spec = _definition(ctx, body)
        sha = spec["conditions_sha256"]
        identity = _profile_digest(spec)
        key = _key(identity)
        require(not lookup(ctx, spec), "profile_exists", Failure.CONFLICT)
        record = {
            "profile_id": "bp_" + identity,
            "conditions_sha256": sha,
            "evaluation": _identity(spec),
            "status": "draft",
        }
    else:
        key = ROOT + segment(ids["profile_id"])
        if op == "bot_profiles_show":
            return profile_context(ctx, ids["profile_id"]).objects.read(key)
        record = objects.read(key)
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
