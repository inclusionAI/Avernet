"""Prompt releases are data on top of an approved mounted adapter, never host imports."""

from uuid import uuid4

from avernet_evolution.core.evolution_strategy.params_schema import (
    validate_parameters_schema,
)
from jsonschema.exceptions import SchemaError

from . import loop_policy
from .bot_run_policy import validate_defaults
from .objects import digest, now, require, segment
from .protocols import Failure
from .releases import Release


def sid_for(name):
    return "st_" + digest(name.encode())[:32]


def publish(ctx, sid, body, files, etag):
    require(
        set(body)
        <= set(
            "name version type template prompt input_schema params_schema description protocol run_defaults".split()
        )
    )
    name, version = body["name"], segment(body["version"])
    require(
        sid == sid_for(name) if sid else True, "strategy_name_changed", Failure.CONFLICT
    )
    key = "strategies/" + sid_for(name)
    record = ctx.objects.read(key, True)
    require(
        bool(record) == bool(sid),
        "strategy_conflict",
        Failure.CONFLICT if record else Failure.MISSING,
    )
    record = record or {
        "strategy_id": sid_for(name),
        "name": name,
        "enabled": True,
        "versions": {},
        "created_at": now(),
    }
    require(record["enabled"], "strategy_disabled", Failure.CONFLICT)
    history = record["versions"].get(version, {"releases": []})
    if history["releases"]:
        require(etag and etag == history["etag"], "release_conflict", Failure.STALE)
    template = body.get("template")
    kind = {"repo-prompt-v1": "repo", "bot-prompt-v1": "bot"}.get(template)
    protocol = ctx.cfg.protocols.get(kind, body.get("protocol"))
    require(protocol in ctx.cfg.protocols.values(), "invalid_protocol")
    if "run_defaults" in body:
        if protocol == ctx.cfg.protocols["repo"]:
            loop_policy.validate(loop_policy.REPO_LIMITS, body["run_defaults"])
        else:
            require(protocol == ctx.cfg.protocols["bot"], "invalid_run_defaults")
            validate_defaults(ctx.cfg, body["run_defaults"])
    ref = name + "@" + version
    Release(ref, protocol, "sha256:" + "0" * 64)
    require(
        ref not in ctx.cfg.templates.values(), "reserved_template", Failure.CONFLICT
    )
    existing = ctx.registry.resolve(ref)
    require(not existing or history["releases"], "strategy_conflict", Failure.CONFLICT)
    schema = body.get(
        "params_schema", {"type": "object", "additionalProperties": False}
    )
    try:
        validate_parameters_schema(schema)
    except SchemaError as exc:
        raise ValueError("invalid parameter schema") from exc
    declared = body.get("input_schema", {})
    require(set(declared) <= {"required_aliases"})
    required = declared.get("required_aliases", [])
    require(
        isinstance(required, list)
        and len(required) <= 16
        and len({segment(a) for a in required}) == len(required)
    )
    release_id = "rel_" + uuid4().hex
    base = None
    if body["type"] == "prompt":
        require(
            template in ("repo-prompt-v1", "bot-prompt-v1")
            and "protocol" not in body
            and set(files) <= {"resources"}
        )
        prompt = body["prompt"]
        require(
            isinstance(prompt, str)
            and 0 < len(prompt.strip()) <= (16000 if kind == "repo" else 3000)
        )
        base = ctx.base(ctx.cfg.templates[kind], protocol)
    else:
        require(
            body["type"] == "bundle"
            and set(files) == {"bundle"}
            and not template
            and "prompt" not in body
        )
    release, resources = ctx.runtime.stage(body, files, protocol, base)
    require(release.ref == ref and release.protocol == protocol, "manifest_mismatch")
    resource = None
    if resources:
        entry = ctx.objects.snapshot(
            "in_" + release_id[4:], name, resources, inline=True
        )
        resource = {k: entry[k] for k in ("input_id", "sha256")}
    info = body | {
        "release_id": release_id,
        "strategy_ref": ref,
        "strategy_id": record["strategy_id"],
        "protocol": protocol,
        "params_schema": schema,
        "digest": release.digest,
        "resources": resource,
        "created_at": now(),
        "template_sha256": base.digest if template else None,
    }
    ctx.objects.write("releases/" + release_id, info, immutable=True)
    history["releases"].append(release_id)
    return activate(ctx, record, info, history)


def activate(ctx, record, info, history):
    version = info["version"]
    history.update(active=info["release_id"], etag=uuid4().hex)
    record["versions"][version] = history
    ctx.registry.activate(info["strategy_ref"], info["digest"])
    ctx.objects.write("strategies/" + record["strategy_id"], record)
    return info | {"status": "active", "etag": history["etag"]}


def resolve(ctx, ref, release_id=None):
    name, version = ref.split("@")
    if ref in ctx.cfg.templates.values():
        require(not release_id)
        kind = next(k for k, v in ctx.cfg.templates.items() if v == ref)
        release = ctx.base(ref, ctx.cfg.protocols[kind])
        return {
            "strategy_ref": ref,
            "protocol": release.protocol,
            "digest": release.digest,
            "release_id": None,
            "template": None,
        }
    record = ctx.objects.read("strategies/" + sid_for(name))
    require(record["enabled"], "strategy_disabled", Failure.CONFLICT)
    history = record["versions"].get(version)
    require(
        history and (not release_id or release_id in history["releases"]),
        "release_not_found",
        Failure.MISSING,
    )
    return ctx.objects.read("releases/" + segment(release_id or history["active"]))
