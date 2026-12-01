"""Operator-only immutable releases. This module never imports strategy source."""

import ast
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from keyword import iskeyword
from pathlib import Path

from jsonschema import Draft202012Validator

from avernet_evolution.core.evolution_strategy import (
    InMemoryStrategyRegistry,
    registration_from_json,
)

from ..core.evolution_strategy.snapshot import (
    COMMAND,
    LIMIT,
    PREFIXES,
    canonical,
    snapshot_ref,
)

MAX_RELEASES = 512
CAPABILITIES = {"experience.sessions@1", "models@1", "candidates@1"}


def _check_schema(node):
    # No resolution outside the submitted schema, including network references.
    if isinstance(node, dict):
        if {"$ref", "$dynamicRef", "$recursiveRef"} & node.keys():
            raise ValueError("schema references are not supported")
        for child in node.values():
            _check_schema(child)
    elif isinstance(node, list):
        for child in node:
            _check_schema(child)


def validate(bundle, image):
    if set(bundle) != {"manifest", "source"} or len(canonical(bundle)) > LIMIT:
        raise ValueError("expected manifest and source (128 KiB total maximum)")
    m, source = bundle["manifest"], bundle["source"]
    if not isinstance(m, dict) or set(m) - {
        "sdk",
        "id",
        "needs",
        "params_schema",
        "mutation_capability",
    }:
        raise ValueError("unknown manifest field")
    if (
        type(m.get("sdk")) is not int
        or m["sdk"] != 1
        or not re.fullmatch(r"(?:dev|sim-dev)/[a-z0-9][a-z0-9._-]{0,62}", m.get("id", ""))
    ):
        raise ValueError("expected sdk: 1 and id: dev/<name>")
    if not isinstance(source, str):
        raise TypeError("strategy.py must be UTF-8 text")
    # Compile only; never execute imports, class bodies or decorators here.
    compile(source, "strategy.py", "exec", dont_inherit=True)
    entries = [n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == "Strategy"]
    if len(entries) != 1:
        raise ValueError("expected one top-level class Strategy")
    entry = entries[0]
    methods = [
        n for n in entry.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "run"
    ]
    if not (
        (not methods and entry.bases) or (len(methods) == 1 and isinstance(methods[0], ast.AsyncFunctionDef))
    ):
        raise ValueError("Strategy requires async run(self, ctx) or an inherited implementation")
    needs = m.get("needs", {})
    if not isinstance(needs, dict) or set(needs) - CAPABILITIES or any(v != {} for v in needs.values()):
        raise ValueError("unsupported capability or capability arguments")
    if "params_schema" in m:
        schema = m["params_schema"]
        _check_schema(schema)
        Draft202012Validator.check_schema(schema)
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError("params_schema must describe an object")
    snapshot = bundle | {"image": image}
    ref = snapshot_ref(snapshot)
    record = {k: v for k, v in m.items() if k != "sdk"} | {
        "version": ref.split("@")[1],
        "runtime": {"kind": "job_worker", "image": image},
    }
    return ref, record, snapshot


class Releases:
    def __init__(self, path: Path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS release (ref TEXT UNIQUE NOT NULL, record TEXT NOT NULL, snapshot TEXT NOT NULL)"
            )

    async def publish(self, bundle, image):
        ref, record, snapshot = validate(bundle, image)
        await InMemoryStrategyRegistry().register(registration_from_json(record), {})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM release WHERE ref=?", (ref,)).fetchone() is None:
                if db.execute("SELECT count(*) FROM release").fetchone()[0] >= MAX_RELEASES:
                    raise ValueError("development release limit reached; use a clean development environment")
                db.execute(
                    "INSERT INTO release VALUES (?, ?, ?)",
                    (ref, canonical(record).decode(), canonical(snapshot).decode()),
                )
        return ref

    def since(self, cursor):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT rowid,record FROM release WHERE rowid>? ORDER BY rowid",
                (cursor,),
            ).fetchall()

    def refs(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [row[0] for row in db.execute("SELECT ref FROM release")]

    def release(self, ref):
        with closing(sqlite3.connect(self.path)) as db:
            record, snapshot = db.execute(
                "SELECT record,snapshot FROM release WHERE ref=?", (ref,)
            ).fetchone()
        return json.loads(record)["runtime"]["image"], json.loads(snapshot)


class LiveRegistry(InMemoryStrategyRegistry):
    def __init__(self, releases):
        super().__init__()
        self.releases, self.cursor = releases, 0

    async def refresh(self):
        for rowid, record in self.releases.since(self.cursor):
            await self.register(registration_from_json(json.loads(record)), {})
            self.cursor = rowid

    async def list(self, **filters):
        await self.refresh()
        return await super().list(**filters)

    async def get(self, strategy_id, version):
        if strategy_id.startswith(PREFIXES):
            await self.refresh()
        return await super().get(strategy_id, version)


@dataclass
class DevLane:
    releases: Releases
    sandbox: object
    command = COMMAND

    def owns(self, ref):
        return isinstance(ref, str) and ref.startswith(PREFIXES)

    def refs(self):
        return self.releases.refs()

    def release(self, ref):
        return self.releases.release(ref)


@dataclass(frozen=True)
class SnapshotPublisher:
    releases: Releases
    image: str  # trusted deployment pin, never taken from a request

    async def publish(self, bundle: dict) -> str:
        if set(bundle) == {"manifest", "entrypoint"}:
            target = bundle["entrypoint"]
            if not isinstance(target, str) or not re.fullmatch(
                r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*", target, re.ASCII
            ):
                raise ValueError("expected module:StrategyClass")
            module, name = target.split(":")
            if any(iskeyword(part) for part in [*module.split("."), name]):
                raise ValueError("invalid entrypoint")
            # Normalizing to a tiny source adapter also works with existing snapshot Workers.
            source = f"from {module} import {name} as _Base\n\nclass Strategy(_Base):\n    pass\n"
            bundle = {"manifest": bundle["manifest"], "source": source}
        return await self.releases.publish(bundle, self.image)
