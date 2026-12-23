"""Owner-scoped, versioned Bot benchmarks and declarative evaluators.

Only trusted runtime protocols execute. Registered data cannot select a URL,
load Python or supply credentials. Runs retain concrete versions and content.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from .objects import digest, encode, now, page, require, segment
from .protocols import Failure

PROFILE = "bot-registered@1.0.0"
KINDS = ("benchmarks", "evaluators")
WRITES = {f"bot_{kind}_{verb}" for kind in KINDS for verb in ("publish", "activate")}
READS = {f"bot_{kind}_{verb}" for kind in KINDS for verb in ("list", "show", "version")}
Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8192)
]
Identifier = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Question(Strict):
    case_id: Identifier
    turns: list[Text] = Field(min_length=1, max_length=16)
    keywords: list[
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
        ]
    ] = Field(default_factory=list, max_length=16)
    reference: list[Text] = Field(default_factory=list, max_length=16)
    category: Identifier | None = None


class Keywords(Strict):
    kind: Literal["keywords"]


class Judge(Strict):
    kind: Literal["llm_judge"]
    model: Text = Field(max_length=128)
    rubric: Text = Field(max_length=4000)
    pass_score: int = Field(ge=1, le=10)


def questions(raw):
    require(isinstance(raw, list) and 1 <= len(raw) <= 80, "invalid_cases")
    rows = TypeAdapter(list[Question]).validate_python(raw)
    require(len({r.case_id for r in rows}) == len(rows), "invalid_cases")
    require(
        all(not r.reference or len(r.reference) == len(r.turns) for r in rows),
        "invalid_reference",
    )
    return [r.model_dump(exclude_none=True) for r in rows]


def evaluator(raw):
    return TypeAdapter(Keywords | Judge).validate_python(raw).model_dump()


def _model_allowed(cfg, rule):
    if rule["kind"] == "llm_judge":
        require(
            rule["model"] in cfg.bot_judge_models,
            "judge_model_not_admitted",
            Failure.DENIED,
        )


def _load(objects, kind, name, version, record):
    require(version in record["versions"], "resource_not_found", Failure.MISSING)
    entry = objects.read(f"bot-{kind}-versions/{name}/{version}")
    require(
        digest(encode(entry)) == record["versions"][version],
        "version_changed",
        Failure.CONFLICT,
    )
    return entry


def _summary(record):
    return {k: record[k] for k in ("name", "active", "etag", "updated_at")} | {
        "versions": [
            {"version": k, "sha256": v} for k, v in sorted(record["versions"].items())
        ]
    }


def dispatch(ctx, op, ids, q, body, etag, seed):
    _, kind, action = op.split("_")
    objects = ctx.objects
    prefix = "bot-" + kind
    if action == "list":
        return page(
            [
                _summary(r)
                for r in objects.list(prefix)
                if q.get("name", "") in r["name"]
            ],
            q,
        )
    name = segment(body["name"] if action == "publish" else ids["name"])
    if action == "publish":
        require(
            len(encode(body)) <= 512 * 1024, "definition_too_large", Failure.TOO_LARGE
        )
    key = prefix + "/" + name
    record = objects.read(key, optional=action == "publish")
    if action == "show":
        return _summary(record)
    if action == "version":
        return _load(objects, kind, name, ids["version"], record)
    version = segment(body["version"])
    if record:
        require(etag == record["etag"], "version_conflict", Failure.STALE)
    else:
        require(not etag, "version_conflict", Failure.STALE)
        record = {"name": name, "versions": {}}
    if action == "publish":
        field = "cases" if kind == "benchmarks" else "rule"
        require(body.keys() == {"name", "version", field}, "invalid_definition")
        require(
            version not in record["versions"], "immutable_version", Failure.CONFLICT
        )
        require(len(record["versions"]) < 100, "version_limit")
        value = questions(body[field]) if field == "cases" else evaluator(body[field])
        if field == "rule":
            _model_allowed(ctx.cfg, value)
        entry = {"name": name, "version": version, field: value}
        require(
            len(encode(entry)) <= 512 * 1024, "definition_too_large", Failure.TOO_LARGE
        )
        objects.write(f"{prefix}-versions/{name}/{version}", entry, immutable=True)
        record["versions"][version] = digest(encode(entry))
    else:
        require(set(body) == {"version"})
        entry = _load(objects, kind, name, version, record)
        if kind == "evaluators":
            _model_allowed(ctx.cfg, entry["rule"])
    record.update(
        active=version, etag=digest(encode([seed, record, version])), updated_at=now()
    )
    objects.write(key, record)
    return _summary(record)


def resolve(ctx, kind, ref):
    require(isinstance(ref, str), "invalid_reference")
    name, sep, version = ref.partition("@")
    name = segment(name)
    record = ctx.objects.read("bot-" + kind + "/" + name)
    version = segment(version) if sep else record["active"]
    return _load(ctx.objects, kind, name, version, record)


def bind(ctx, config):
    require(
        set(config)
        <= {"profile_ref", "benchmark_ref", "evaluator_ref", "timeout_s", "mode"}
        and config.get("mode", "paired") == "paired",
        "incompatible_profile",
    )
    bench = resolve(ctx, "benchmarks", config["benchmark_ref"])
    judge = resolve(ctx, "evaluators", config["evaluator_ref"])
    _model_allowed(ctx.cfg, judge["rule"])
    rows = bench["cases"]
    if judge["rule"]["kind"] == "keywords":
        require(all(r["keywords"] for r in rows), "missing_keywords")
    timeout = config.get("timeout_s", 86400)
    require(type(timeout) is int and 60 <= timeout <= 86400, "invalid_timeout")
    plan = {
        "benchmark_ref": bench["name"] + "@" + bench["version"],
        "evaluator_ref": judge["name"] + "@" + judge["version"],
        "rule": judge["rule"],
        "protocol": 1,
    }
    return {
        "evaluator_ref": ctx.cfg.profiles[ctx.cfg.approval_profiles["bot"]][
            "evaluator_ref"
        ],
        "requested_mode": "paired",
        "eval_timeout_s": timeout,
        "bot_eval_cases": rows,
        "bot_plan": plan,
        "conditions_sha256": digest(encode([plan, rows])),
    }


def verified_cases(spec):
    from .cases import conditions, parse_cases

    plan = spec.get("bot_plan")
    if plan is None:
        cases = parse_cases(spec["bot_eval_cases"])
        fingerprint = conditions(cases)
    else:
        cases = questions(spec["bot_eval_cases"])
        if (
            plan["protocol"] != 1
            or evaluator(plan["rule"]) != plan["rule"]
            or (
                plan["rule"]["kind"] == "keywords"
                and not all(row["keywords"] for row in cases)
            )
        ):
            raise ValueError("invalid evaluator")
        fingerprint = digest(encode([plan, cases]))
    if spec["conditions_sha256"] != fingerprint:
        raise ValueError("unexpected evaluation conditions")
    return cases


def pinned(config, plan):
    return config | {key: plan[key] for key in ("benchmark_ref", "evaluator_ref")}
