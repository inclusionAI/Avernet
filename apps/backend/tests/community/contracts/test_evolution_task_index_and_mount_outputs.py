"""Contract tests for ac_evolution_task_index DDL/ORM, SQL repository, params merge, and mount_v1 output checks."""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest
from avernet_evolution.core.evolution_strategy import (
    Completion,
    ExitStatus,
    LocalSubagentRunner,
    RepoMutationScope,
    SubagentResult,
)
from avernet_evolution.plugins.mount_step import execute_mounted
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.base import Base
from agentclaw.community.core.evolution_runs.mount_outputs import (
    merge_and_validate_params,
    verify_mounted_strategy_output,
)
from agentclaw.community.core.evolution_runs.task_index_orm import (
    EvolutionTaskIndexModel,
)
from agentclaw.community.core.repository.implementations.evolution_task_index import (
    SqlEvolutionTaskIndexRepository,
)

_SQL_FILE = (
    Path(__file__).resolve().parents[3] / "sql/2026_12_10_evolution_task_index.sql"
)
_AICODING_DIR = (
    Path(__file__).resolve().parents[4]
    / "evolution/examples/image-strategies/aicoding-rsi"
)
_FORBIDDEN_TYPES = {"bit", "float", "double", "datetime", "enum", "set"}


class _SqliteDb:
    def __init__(self) -> None:
        self._engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(
            self._engine, tables=[EvolutionTaskIndexModel.__table__]
        )
        self._session_factory = sessionmaker(bind=self._engine)

    @contextmanager
    def orm_session(self):
        session = self._session_factory()
        try:
            yield session
        finally:
            session.close()

    @contextmanager
    def transactional_orm_session(self):
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def test_task_index_ddl_matches_orm_and_oceanbase_rules() -> None:
    body = "\n".join(
        line
        for line in _SQL_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("--")
    )
    match = re.search(r"CREATE TABLE(?:\s+IF NOT EXISTS)?\s+`(\w+)`\s*\(", body)
    assert match is not None
    assert match.group(1) == EvolutionTaskIndexModel.__tablename__

    columns: dict[str, str] = {}
    indexes: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith(("UNIQUE KEY", "KEY ")):
            indexes.append(stripped)
            continue
        col_match = re.match(r"^\s*`(\w+)`\s+(.+?),?$", line)
        if col_match and not stripped.startswith(("PRIMARY", "UNIQUE", "KEY")):
            columns[col_match.group(1)] = col_match.group(2).strip()

    orm_cols = [c.name for c in EvolutionTaskIndexModel.__table__.columns]
    assert sorted(columns) == sorted(orm_cols)
    assert "gmt_create" in columns and "gmt_modified" in columns
    assert re.search(r"on\s+update\s+current_timestamp", columns["gmt_modified"], re.I)

    tail = body.rsplit(")", 1)[-1]
    assert re.search(r"COMMENT\s*=\s*'[^']+'", tail)
    assert "ENGINE=" not in tail.upper()
    for name, decl in columns.items():
        assert re.search(r"COMMENT\s+'[^']+'", decl), name
        col_type = decl.split()[0].lower().split("(")[0]
        assert col_type not in _FORBIDDEN_TYPES, name
    for idx in indexes:
        assert re.search(r"\bGLOBAL\b", idx), idx


def test_sql_task_index_repository_roundtrip_and_failure_preservation() -> None:
    repo = SqlEvolutionTaskIndexRepository(_SqliteDb())  # type: ignore[arg-type]
    assert repo.export_analyses_index("scope_a")["tasks"] == {}

    first_doc = {
        "schema_version": 1,
        "fingerprint_version": 1,
        "tasks": {
            "agentclaw/W1/D1": {
                "last_completed": {
                    "evidence_fingerprint": "f" * 64,
                    "artifact": "judge/agentclaw/W1/D1/run1.md",
                    "run_id": "run1",
                },
                "attempt": {
                    "run_id": "run1",
                    "evidence_fingerprint": "f" * 64,
                    "status": "completed",
                },
            }
        },
    }
    assert (
        repo.merge_analyses_index(
            "scope_a", "run1", first_doc, artifact_prefix="rsi/runs/run1/out/artifacts"
        )
        == 1
    )

    exported = repo.export_analyses_index("scope_a")
    entry = exported["tasks"]["agentclaw/W1/D1"]
    assert entry["last_completed"]["evidence_fingerprint"] == "f" * 64
    assert (
        entry["last_completed"]["artifact"]
        == "rsi/runs/run1/out/artifacts/judge/agentclaw/W1/D1/run1.md"
    )
    assert repo.export_analyses_index("scope_b")["tasks"] == {}

    # A subsequent failed attempt must preserve the prior last_completed fingerprint.
    failed_doc = {
        "schema_version": 1,
        "fingerprint_version": 1,
        "tasks": {
            "agentclaw/W1/D1": {
                "last_completed": None,
                "attempt": {
                    "run_id": "run2",
                    "evidence_fingerprint": "e" * 64,
                    "status": "failed",
                    "reason": "timeout",
                },
            }
        },
    }
    repo.merge_analyses_index("scope_a", "run2", failed_doc)
    after_fail = repo.export_analyses_index("scope_a")["tasks"]["agentclaw/W1/D1"]
    assert after_fail["last_completed"]["evidence_fingerprint"] == "f" * 64
    assert after_fail["attempt"]["status"] == "failed"
    assert after_fail["attempt"]["reason"] == "timeout"

    with pytest.raises(ValueError, match="invalid task_key"):
        repo.merge_analyses_index(
            "scope_a",
            "run3",
            {"schema_version": 1, "tasks": {"bad-key": {"attempt": {"status": "failed"}}}},
        )


@pytest.mark.parametrize(
    "entry", ["bad", {"attempt": "bad"}, {"last_completed": "bad"}]
)
def test_reject_malformed_task_before_merge(entry) -> None:
    repo = SqlEvolutionTaskIndexRepository(_SqliteDb())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid task index entry"):
        repo.merge_analyses_index(
            "scope", "run", {"schema_version": 1, "tasks": {"app/ns/id": entry}}
        )


def test_targeted_replay_updates_one_row_and_does_not_replay_old_failures() -> None:
    from sqlalchemy import event

    db = _SqliteDb()
    repo = SqlEvolutionTaskIndexRepository(db)  # type: ignore[arg-type]
    scope = "pilot"
    tasks = {
        f"app/ns/{i}": {
            "attempt": {"run_id": "old", "status": "completed"},
            "last_completed": {
                "run_id": "old",
                "artifact": f"judge/{i}.md",
                "evidence_fingerprint": "a" * 64,
            },
        }
        for i in range(16)
    }
    tasks["app/ns/16"] = {"attempt": {"run_id": "old", "status": "failed"}}
    repo.merge_analyses_index(
        scope,
        "old",
        {"schema_version": 1, "tasks": tasks},
        artifact_prefix="old/artifacts",
    )
    snapshot = repo.export_analyses_index(scope)
    assert snapshot["tasks"]["app/ns/16"]["attempt"]["run_id"] is None
    assert repo.merge_analyses_index(scope, "new", snapshot) == 0
    snapshot["tasks"]["app/ns/0"] = {
        "attempt": {"run_id": "new", "status": "completed"},
        "last_completed": {
            "run_id": "new",
            "artifact": "judge/0.md",
            "evidence_fingerprint": "b" * 64,
        },
    }
    updates = []

    @event.listens_for(db._engine, "before_cursor_execute")
    def capture_updates(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE ac_evolution_task_index"):
            updates.append(len(parameters) if executemany else 1)

    for _ in range(2):
        merged = repo.merge_analyses_index(
            scope, "new", snapshot, artifact_prefix="new/artifacts"
        )
        assert merged == 1
        assert updates == [1]
    saved = repo.export_analyses_index(scope)["tasks"]
    assert saved["app/ns/0"]["last_completed"]["artifact"] == "new/artifacts/judge/0.md"
    for key in set(saved) - {"app/ns/0"}:
        assert saved[key] == snapshot["tasks"][key]

    # A failed retry carries the old successful artifact verbatim.
    previous = saved["app/ns/0"]["last_completed"]
    saved["app/ns/0"]["attempt"] = {"run_id": "retry", "status": "failed"}
    repo.merge_analyses_index(
        scope,
        "retry",
        {"schema_version": 1, "tasks": saved},
        artifact_prefix="retry/artifacts",
    )
    retried = repo.export_analyses_index(scope)["tasks"]["app/ns/0"]
    assert retried["last_completed"] == previous
    assert retried["attempt"]["status"] == "failed"


def test_merge_and_validate_params_enforces_schema() -> None:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "max_themes": {"type": "integer", "minimum": 1},
            "analysis_only": {"type": "boolean"},
        },
    }
    merged = merge_and_validate_params(schema, {"max_themes": 1}, {"analysis_only": True})
    assert merged == {"max_themes": 1, "analysis_only": True}

    with pytest.raises(ValueError, match="failed schema validation"):
        merge_and_validate_params(schema, {"max_themes": 0}, None)

    with pytest.raises(ValueError, match="does not declare params_schema"):
        merge_and_validate_params(None, None, {"unexpected": True})


def test_backend_verifies_mount_v1_output_and_persists_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(_AICODING_DIR))
    shared, run_in, work, out = (
        tmp_path / "shared",
        tmp_path / "run_in",
        tmp_path / "work",
        tmp_path / "out",
    )
    for d in (shared, run_in, work, out):
        d.mkdir()

    src = tmp_path / "src_ocb"
    src.mkdir()
    subprocess.run(["git", "-C", str(src), "init", "-b", "dev"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(src), "config", "user.email", "t@e.invalid"], check=True)
    subprocess.run(["git", "-C", str(src), "config", "user.name", "T"], check=True)
    (src / "docs").mkdir()
    (src / "docs/README.md").write_text("# Docs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(src), "add", "."], check=True)
    subprocess.run(["git", "-C", str(src), "commit", "-m", "init"], check=True, capture_output=True)
    sha = subprocess.run(
        ["git", "-C", str(src), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    bundle = shared / "repos/ocb" / f"{sha}.bundle"
    bundle.parent.mkdir(parents=True)
    subprocess.run(["git", "-C", str(src), "bundle", "create", str(bundle), "HEAD"], check=True, capture_output=True)

    tdir = shared / "aicoding/tasks/agentclaw/W1/D500"
    sdir = tdir / "sessions/s1/20261210T000000Z"
    sdir.mkdir(parents=True)
    (tdir / "task.json").write_text(
        json.dumps(
            {
                "app": "agentclaw",
                "space_id": "W1",
                "dima_id": "D500",
                "title": "Roundtrip check",
                "current": {"status": "Closed", "terminal_review_eligible": True},
                "prs": [],
                "sessions": ["s1"],
            }
        )
    )
    (tdir / "dima.json").write_text('{"feedback": "clarify doc"}\n')
    with gzip.open(sdir / "rollout.jsonl.gz", "wb") as gz:
        gz.write(b"{}\n")

    class _Models:
        async def complete(self, *, messages, model=None, max_tokens=4096) -> Completion:
            return Completion(
                text=json.dumps(
                    {
                        "selected": {
                            "title": "Add doc",
                            "rationale": "Clarify doc rule",
                            "repos": ["ocb"],
                            "task_keys": ["agentclaw/W1/D500"],
                            "scope_mode": "repo_scoped",
                            "instructions": "Add docs/note.md",
                        }
                    }
                ),
                model="stub",
                cost_usd=0.01,
            )

    async def handle(role, prompt, workdir, read_only, max_turns):
        if role == "judge":
            return SubagentResult(role="judge", exit_status=ExitStatus.COMPLETED, text="Deviation found")
        if role == "optimizer":
            (workdir / "docs/note.md").write_text("# Note\n", encoding="utf-8")
            return SubagentResult(role="optimizer", exit_status=ExitStatus.COMPLETED, text="Edited")
        return SubagentResult(
            role="reviewer",
            exit_status=ExitStatus.COMPLETED,
            text=json.dumps({"approved": True, "notes": "ok"}),
        )

    job = {
        "io_mode": "mount_v1",
        "profile": "aicoding-rsi@1",
        "stage": "strategy",
        "run_id": "run_be_01",
        "attempt": 1,
        "ref": "examples/aicoding-rsi@1.0.0",
        "paths": {
            "shared_dir": str(shared),
            "run_input_dir": str(run_in),
            "work_dir": str(work),
            "output_dir": str(out),
        },
        "frozen": {"archive_sha": sha, "repos": {"ocb": {"sha": sha, "bundle": f"repos/ocb/{sha}.bundle"}}},
        "mutation_scope": {"repo_allowlist": ["ocb:docs/**"], "repo_pins": ["*:.github/**"]},
        "params": {},
    }
    asyncio.run(
        execute_mounted(
            job,
            manifest_path=_AICODING_DIR / "strategy.json",
            models=_Models(),
            subagents=LocalSubagentRunner(handle),
        )
    )

    scope = RepoMutationScope(allowlist=("ocb:docs/**",), pins=("*:.github/**",))
    verified = verify_mounted_strategy_output(
        out,
        expected_run_id="run_be_01",
        expected_ref="examples/aicoding-rsi@1.0.0",
        frozen_repo_shas={"ocb": sha},
        repo_scope=scope,
    )
    assert len(verified["repo_patches"]) == 1
    assert verified["repo_patches"][0].changed_paths == ("docs/note.md",)
    assert verified["state"] is not None

    # Persist into SQL task index and confirm export matches
    repo = SqlEvolutionTaskIndexRepository(_SqliteDb())  # type: ignore[arg-type]
    assert repo.merge_analyses_index("scope_rt", "run_be_01", verified["state"]) == 1
    assert "agentclaw/W1/D500" in repo.export_analyses_index("scope_rt")["tasks"]

    # Tampering with an output file must fail digest verification
    (out / "summary.json").write_text('{"tampered": true}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="digest mismatch"):
        verify_mounted_strategy_output(
            out,
            expected_run_id="run_be_01",
            expected_ref="examples/aicoding-rsi@1.0.0",
            frozen_repo_shas={"ocb": sha},
            repo_scope=scope,
        )
