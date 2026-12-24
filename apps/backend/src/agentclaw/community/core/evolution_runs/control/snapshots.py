"""Resolve repository inputs and bind only complete, receiver-issued baseline receipts."""

import json
import re

from .objects import require, segment
from .protocols import Failure


def check_pins(pins, repositories):
    require(
        isinstance(pins, dict)
        and pins
        and set(pins) == set(repositories)
        and all(
            isinstance(sha, str) and re.fullmatch("[a-f0-9]{40}", sha)
            for sha in pins.values()
        ),
        "snapshot_unavailable",
        Failure.UNAVAILABLE,
    )
    return [f"{name}={pins[name]}" for name in sorted(pins)]


def check_evaluation_pins(expected, actual):
    require(expected == actual, "evaluation_snapshot_mismatch", Failure.CONFLICT)


def baseline(ctx, profile):
    if profile["kind"] != "repo":
        return None
    conditions = profile["conditions_sha256"]
    raw = ctx.registry.read(
        ctx.registry.root + "baselines/" + segment(conditions) + ".json"
    )
    if not raw:
        return None
    entry = json.loads(raw)
    require(
        isinstance(entry, dict)
        and isinstance(entry.get("baseline_id"), str)
        and entry.get("conditions_sha256") == conditions
        and entry.get("evaluator_ref") == profile["evaluator_ref"]
        and type(entry.get("total")) is int
        and entry["total"] == profile["total"]
        and type(entry.get("scored")) is int
        and entry["scored"] == entry["total"] > 0
        and type(entry.get("unknown")) is int
        and entry["unknown"] == 0
        and entry.get("complete") is True
        and isinstance(entry.get("scores_sha256"), str)
        and re.fullmatch("[a-f0-9]{64}", entry["scores_sha256"]),
        "baseline_unavailable",
        Failure.UNAVAILABLE,
    )
    check_pins(
        entry.get("pins"), ctx.cfg.snapshot_repositories or (ctx.cfg.repository,)
    )
    return {
        "baseline_id": segment(entry["baseline_id"]),
        "pins": entry["pins"],
        "scores_sha256": entry["scores_sha256"],
        "conditions_sha256": conditions,
    }


def bind_baseline(ctx, config, pins):
    if not config or "baseline_id" not in config:
        return None
    reference = baseline(ctx, ctx.cfg.profiles[config["profile_ref"]])
    require(
        reference and reference["baseline_id"] == segment(config["baseline_id"]),
        "baseline_unavailable",
        Failure.CONFLICT,
    )
    if pins:
        require(
            sorted(pins)
            == check_pins(
                reference["pins"],
                ctx.cfg.snapshot_repositories or (ctx.cfg.repository,),
            ),
            "baseline_snapshot_mismatch",
            Failure.CONFLICT,
        )
    return reference


def resolve_source(ctx, ref):
    cfg = ctx.cfg
    require(isinstance(ref, str), "invalid_ref")
    if cfg.snapshot_ref and (
        ref == cfg.snapshot_ref or re.fullmatch("[a-f0-9]{40}", ref)
    ):
        return [], {
            "ref": ref,
            "repository": cfg.repository,
            "repositories": list(cfg.snapshot_repositories),
        }
    require(
        ref in cfg.allowed_refs or re.fullmatch("[a-f0-9]{40}", ref),
        "target_changed",
        Failure.CONFLICT,
    )
    latest = json.loads(ctx.registry.read("rsi/shared/repos/latest.json") or b"{}")
    require(
        isinstance(latest, dict) and cfg.repository in latest,
        "snapshot_unavailable",
        Failure.UNAVAILABLE,
    )
    pins = {
        name: entry.get("sha")
        for name, entry in latest.items()
        if isinstance(entry, dict)
    }
    frozen = check_pins(pins, cfg.snapshot_repositories or latest)
    require(
        ref in cfg.allowed_refs or ref == pins[cfg.repository],
        "target_changed",
        Failure.CONFLICT,
    )
    return frozen, None


def resolve_job(store, spec, api, deadline, now):
    """The trusted worker alone resolves mutable refs. Never use a shared 'latest' as fallback."""
    source = api["snapshot_request"]
    root = f"rsi/registry/{segment(api['environment'])}/snapshots/"
    rid = segment(spec.run_id)
    key = root + "requests/" + rid + ".json"
    request = {"run_id": rid, "source": source, "deadline": deadline}
    # A crash between publishing the request and checkpointing must not
    # extend its lifetime or change its identity on recovery.
    existing = store.read_bytes(key)
    if existing is not None:
        saved = json.loads(existing)
        previous = saved.get("deadline")
        require(
            type(previous) in (float, int)
            and previous <= deadline
            and saved == request | {"deadline": previous},
            "snapshot_request_mismatch",
            Failure.CONFLICT,
        )
        deadline = previous
        request = saved
    else:
        store.write_bytes(key, json.dumps(request, sort_keys=True).encode())
    require(now < deadline, "snapshot_timeout", Failure.CONFLICT)
    raw = store.read_bytes(root + "results/" + rid + ".json")
    if raw is None:
        return None, deadline
    result = json.loads(raw)
    require(
        result.get("request") == request and result.get("status") == "ready",
        "snapshot_resolution_failed",
        Failure.CONFLICT,
    )
    pins = result.get("pins")
    if "targets" in source:
        frozen = check_pins(pins, [row["name"] for row in source["targets"]])
        for row in source["targets"]:
            if re.fullmatch("[a-f0-9]{40}", row["ref"]):
                require(pins[row["name"]] == row["ref"], "target_changed", Failure.CONFLICT)
        return frozen, deadline
    frozen = check_pins(pins, source["repositories"])
    if re.fullmatch("[a-f0-9]{40}", source["ref"]):
        require(
            pins[source["repository"]] == source["ref"],
            "target_changed",
            Failure.CONFLICT,
        )
    return frozen, deadline
