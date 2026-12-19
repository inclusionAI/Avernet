"""End-to-end local tests for the reference AICoding RSI strategy on StrategyContext v2."""

from __future__ import annotations

import gzip
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from avernet_evolution.core.evolution_strategy import (
    Budget,
    Completion,
    ExitStatus,
    LocalArtifacts,
    LocalRepoFactory,
    LocalStateStore,
    LocalSubagentRunner,
    LocalTaskArchive,
    RepoMutationScope,
    StaticRevision,
    SubagentResult,
    build_context,
    run_once,
)

ROOT = Path(__file__).resolve().parents[3]
STRATEGY_FILE = ROOT / "examples/image-strategies/aicoding-rsi/aicoding_strategy.py"
INDEX_SCRIPT = ROOT / "scripts/sync/build_tasks_index.py"
PARENT = StaticRevision(id="sha256:" + "0" * 64, seq="r1", files={})


def _load_strategy_module():
    spec = importlib.util.spec_from_file_location("aicoding_rsi_example", STRATEGY_FILE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _create_ocb_bundle(tmp_path: Path) -> tuple[str, Path]:
    repo = tmp_path / "src_ocb"
    repo.mkdir()
    _git(repo, "init", "-b", "dev")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "AGENTS.md").write_text("# OCB Agents\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs/README.md").write_text("# Docs Index\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    sha = _git(repo, "rev-parse", "HEAD")
    bundle = tmp_path / f"ocb-{sha}.bundle"
    _git(repo, "bundle", "create", str(bundle), "HEAD")
    return sha, bundle


def _seed_task_archive(tmp_path: Path) -> Path:
    archive = tmp_path / "archive"
    specs = [
        (
            "agentclaw",
            "W1",
            "D101",
            "Closed",
            True,
            "Engineer rejected caller assumption for distributed engine",
        ),
        ("agentclaw", "W1", "D102", "Closed", True, "Looks good, minor doc clarification"),
        ("agentclaw", "W1", "D103", "InProgress", False, "Still running, not terminal yet"),
    ]
    for app, space, dima_id, status, eligible, feedback in specs:
        tdir = archive / "tasks" / app / space / dima_id
        sdir = tdir / "sessions" / f"sess-{dima_id}" / "20261209T000000Z"
        sdir.mkdir(parents=True)
        (tdir / "task.json").write_text(
            json.dumps(
                {
                    "app": app,
                    "space_id": space,
                    "dima_id": dima_id,
                    "title": f"Ticket {dima_id}",
                    "current": {"status": status, "terminal_review_eligible": eligible},
                    "prs": [],
                    "sessions": [f"sess-{dima_id}"],
                }
            ),
            encoding="utf-8",
        )
        (tdir / "dima.json").write_text(
            json.dumps({"workItemId": dima_id, "feedback": feedback}, ensure_ascii=False),
            encoding="utf-8",
        )
        with gzip.open(sdir / "rollout.jsonl.gz", "wb") as gz:
            gz.write(b'{"event":"tool_call","tool":"rg"}\n')
    return archive


class _StubModels:
    def __init__(self, reply: dict) -> None:
        self._reply = reply
        self.calls: list[list[dict]] = []

    async def complete(self, *, messages, model=None, max_tokens=4096) -> Completion:
        self.calls.append(messages)
        return Completion(text=json.dumps(self._reply), model="stub-model", cost_usd=0.05)


def test_aicoding_rsi_full_loop_incremental_skip_and_rejudge(tmp_path: Path) -> None:
    Strategy = _load_strategy_module().Strategy
    ocb_sha, ocb_bundle = _create_ocb_bundle(tmp_path)
    archive_dir = _seed_task_archive(tmp_path)

    # Verify build_tasks_index.py matches LocalTaskArchive fingerprints byte-for-byte
    index_out = archive_dir / "tasks-index.json"
    subprocess.run(
        [
            sys.executable,
            str(INDEX_SCRIPT),
            str(archive_dir / "tasks"),
            "--archive-sha",
            ocb_sha,
            "--output",
            str(index_out),
        ],
        check=True,
    )
    archive = LocalTaskArchive(archive_dir)

    scope = RepoMutationScope(allowlist=("ocb:docs/**", "ocb:AGENTS.md"), pins=("*:.github/**",))
    state_dir = tmp_path / "state"
    artifacts_dir = tmp_path / "artifacts"

    judge_marker = "INTERNAL_JUDGE_NOTE_DO_NOT_LEAK"

    def make_handler(*, approve_review: bool = True):
        async def handle(
            role: str, prompt: str, workdir: Path | None, read_only: bool, max_turns: int
        ) -> SubagentResult:
            if role == "judge":
                assert read_only is True
                assert workdir is not None and (workdir / "dima.json").is_file()
                return SubagentResult(
                    role="judge",
                    exit_status=ExitStatus.COMPLETED,
                    text=f"Judge finding for workdir={workdir.name}; {judge_marker}",
                    turns=3,
                    cost_usd=0.02,
                )
            if role == "optimizer":
                assert read_only is False
                assert workdir is not None
                (workdir / "docs/engine-capabilities.md").write_text(
                    "# Engine Capabilities\n\n| Engine | Mode |\n| --- | --- |\n| Distributed | Shared |\n",
                    encoding="utf-8",
                )
                return SubagentResult(
                    role="optimizer", exit_status=ExitStatus.COMPLETED, text="Updated docs", turns=4
                )
            if role == "reviewer":
                assert read_only is True
                assert judge_marker not in prompt  # strict isolation from Judge transcript
                assert "engine-capabilities.md" in prompt
                return SubagentResult(
                    role="reviewer",
                    exit_status=ExitStatus.COMPLETED,
                    text=json.dumps({"approved": approve_review, "notes": "checked"}),
                    turns=2,
                )
            raise AssertionError(f"unexpected role {role}")

        return handle

    synth_plan = {
        "selected": {
            "title": "Document distributed engine capability matrix",
            "rationale": "Clarify distributed engine boundaries to prevent repeated caller errors.",
            "repos": ["ocb"],
            "task_keys": ["agentclaw/W1/D101"],
            "scope_mode": "repo_scoped",
            "instructions": "Add docs/engine-capabilities.md in ocb.",
        }
    }

    # --- Run 1: Initial discovery judges 2 terminal tasks, optimizes, reviews, submits 1 RepoPatch ---
    state1 = LocalStateStore(output_dir=state_dir)
    artifacts1 = LocalArtifacts(output_dir=artifacts_dir)
    subagents1 = LocalSubagentRunner(make_handler(approve_review=True))
    ctx1 = build_context(
        parent=PARENT,
        run_id="run_001",
        granted=[
            "candidates@1",
            "models@1",
            "state.kv@1",
            "experience.tasks@1",
            "repos.readonly@1",
            "agents.isolated@1",
        ],
        state=state1,
        experience=archive,
        repos=LocalRepoFactory({"ocb": (ocb_sha, ocb_bundle)}, tmp_path / "work1", scope=scope),
        subagents=subagents1,
        models=_StubModels(synth_plan),
        artifacts=artifacts1,
        repo_mutation_scope=scope,
    )
    summary1 = run_once(Strategy(), ctx1)
    assert summary1.metrics["tasks_scanned"] == 3.0
    assert summary1.metrics["tasks_judged"] == 2.0
    assert summary1.metrics["tasks_skipped"] == 1.0  # D103 non-terminal
    assert summary1.metrics["candidates_submitted"] == 1.0
    assert len(ctx1.candidates.submitted) == 1
    submitted = next(iter(ctx1.candidates.submitted.values()))
    assert submitted.scope_mode == "repo_scoped"
    assert submitted.repo_patches[0].changed_paths == ("docs/engine-capabilities.md",)
    assert (artifacts_dir / "review_report.md").is_file()
    assert (artifacts_dir / "daily_report.md").is_file()
    assert [c.role for c in subagents1.calls] == ["judge", "judge", "optimizer", "reviewer"]

    # --- Run 2: Same archive with persisted state -> skips all unchanged tasks (0 Judge calls) ---
    subagents2 = LocalSubagentRunner(make_handler(approve_review=True))
    ctx2 = build_context(
        parent=PARENT,
        run_id="run_002",
        granted=ctx1.granted,
        state=LocalStateStore(input_dir=state_dir, output_dir=state_dir),
        experience=archive,
        repos=LocalRepoFactory({"ocb": (ocb_sha, ocb_bundle)}, tmp_path / "work2", scope=scope),
        subagents=subagents2,
        models=_StubModels(synth_plan),
        repo_mutation_scope=scope,
    )
    summary2 = run_once(Strategy(), ctx2)
    assert summary2.metrics["tasks_judged"] == 0.0
    assert summary2.metrics["tasks_skipped"] == 3.0
    assert len(subagents2.calls) == 0
    assert len(ctx2.candidates.submitted) == 0

    # --- Run 3: New engineer feedback on D102 changes its fingerprint -> re-judges ONLY D102 ---
    (archive_dir / "tasks/agentclaw/W1/D102/dima.json").write_text(
        json.dumps({"workItemId": "D102", "feedback": "Post-terminal rollback comment"}),
        encoding="utf-8",
    )
    index_out.unlink()  # force direct scan reflecting updated dima.json
    subagents3 = LocalSubagentRunner(make_handler(approve_review=False))  # Reviewer rejects
    ctx3 = build_context(
        parent=PARENT,
        run_id="run_003",
        granted=ctx1.granted,
        state=LocalStateStore(input_dir=state_dir, output_dir=state_dir),
        experience=LocalTaskArchive(archive_dir),
        repos=LocalRepoFactory({"ocb": (ocb_sha, ocb_bundle)}, tmp_path / "work3", scope=scope),
        subagents=subagents3,
        models=_StubModels(synth_plan),
        repo_mutation_scope=scope,
    )
    summary3 = run_once(Strategy(), ctx3)
    assert summary3.metrics["tasks_judged"] == 1.0  # only D102 re-judged
    assert summary3.metrics["candidates_submitted"] == 0.0  # rejected by Reviewer
    assert len(ctx3.candidates.submitted) == 0
    # State STILL persisted D102's updated fingerprint despite reviewer rejection
    persisted = json.loads((state_dir / "analyses/index.json").read_text(encoding="utf-8"))
    assert persisted["tasks"]["agentclaw/W1/D102"]["last_completed"]["run_id"] == "run_003"


def test_aicoding_rsi_stops_cleanly_on_cancel_budget_and_analysis_only(tmp_path: Path) -> None:
    Strategy = _load_strategy_module().Strategy
    ocb_sha, ocb_bundle = _create_ocb_bundle(tmp_path)
    archive = LocalTaskArchive(_seed_task_archive(tmp_path))
    granted = [
        "candidates@1",
        "models@1",
        "state.kv@1",
        "experience.tasks@1",
        "repos.readonly@1",
        "agents.isolated@1",
    ]

    # Cancelled before start
    ctx_cancel = build_context(parent=PARENT, granted=granted)
    ctx_cancel.cancelled.cancel()
    assert "Stopped" in run_once(Strategy(), ctx_cancel).summary

    # Zero budget before start
    ctx_budget = build_context(parent=PARENT, granted=granted, budget=Budget(max_usd=0.0, max_wall_clock_s=0))
    assert "Stopped" in run_once(Strategy(), ctx_budget).summary

    # analysis_only skips Optimizer/Reviewer/Candidate submission while persisting Judge state
    async def judge_only(role, prompt, workdir, read_only, max_turns):
        assert role == "judge"
        return SubagentResult(role="judge", exit_status=ExitStatus.COMPLETED, text="analysis only")

    state = LocalStateStore()
    ctx_ao = build_context(
        parent=PARENT,
        granted=granted,
        params={"analysis_only": True},
        state=state,
        experience=archive,
        repos=LocalRepoFactory({"ocb": (ocb_sha, ocb_bundle)}, tmp_path / "work_ao"),
        subagents=LocalSubagentRunner(judge_only),
        models=_StubModels({"selected": None}),
    )
    res = run_once(Strategy(), ctx_ao)
    assert res.metrics["tasks_judged"] == 2.0
    assert res.metrics["candidates_submitted"] == 0.0
    assert "analyses/index" in state.written


def test_host_skill_only_proposes_edits_inside_the_authorized_scope(tmp_path: Path) -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import pytest

    _create_ocb_bundle(tmp_path)
    root = tmp_path / "src_ocb"
    optimize = _load_strategy_module()._optimize_markdown
    scope = RepoMutationScope(allowlist=("ocb:**/*.md",), pins=("ocb:AGENTS.md",))
    agent = AsyncMock()
    from avernet_evolution.core.evolution_strategy.storage import RunStorage

    ctx = SimpleNamespace(repo_mutation_scope=scope, subagents=agent, storage=RunStorage())

    def answer(payload):
        return SubagentResult(
            role="skill/optimizer", exit_status=ExitStatus.COMPLETED, text=json.dumps(payload)
        )

    agent.run.return_value = answer({"old": "Docs Index", "new": "Guide"})
    assert asyncio.run(optimize(ctx, root, "ocb", "Update the heading"))
    assert (root / "docs/README.md").read_text() == "# Guide\n"
    call = agent.run.await_args.kwargs
    assert call["skill"] == "optimizer"
    assert call["inputs"]["path"] == "docs/README.md"
    agent.run.return_value = answer({"old": "Docs Index", "new": "Stale edit"})
    with pytest.raises(ValueError, match="stale"):
        asyncio.run(optimize(ctx, root, "ocb", "Do not edit stale text"))
    agent.run.return_value = answer({"no_change": "insufficient evidence"})
    assert not asyncio.run(optimize(ctx, root, "ocb", "Reconsider"))
    source = root / "docs/README.md"
    source.write_text("preface " * 12000 + "\n# Old heading\n")
    agent.run.side_effect = [
        answer({"old": "# Old heading", "new": "# Revised heading"}),
    ]
    assert asyncio.run(optimize(ctx, root, "ocb", "Clarify the last heading"))
    assert source.read_text().endswith("# Revised heading\n")
    assert (
        asyncio.run(ctx.storage.read("output/optimizer/source.md"))
        == b"preface " * 12000 + b"\n# Old heading\n"
    )
    agent.run.side_effect = None
    ctx.repo_mutation_scope = RepoMutationScope(allowlist=("ocb:**/*.md",))
    agent.run.return_value = answer({"path": "../other.md"})
    with pytest.raises(ValueError, match="outside"):
        asyncio.run(optimize(ctx, root, "ocb", "Choose an allowed file"))
    assert (root / "AGENTS.md").read_text() == "# OCB Agents\n"


@pytest.mark.parametrize("last_judge_timeout", [False, True])
def test_mounted_host_skill_produces_reviewed_repo_patch(tmp_path: Path, last_judge_timeout: bool) -> None:
    import asyncio
    import hashlib

    from avernet_evolution.plugins.mount_step import execute_mounted
    from avernet_evolution.plugins.plugin_bundle import stage_plugin_bundle

    sha, bundle = _create_ocb_bundle(tmp_path)
    root = _seed_task_archive(tmp_path) / "tasks/agentclaw/W1/D101"
    (root / "SKILL.md").write_text("# original instructions")
    (root / "rollout.txt").write_text("trace line\n" * 20000 + "tail-marker")
    pr = root / "prs/123"
    pr.mkdir(parents=True)
    (pr / "review-comments.json").write_text('["review detail"]')
    (pr / "pr.json").write_text('{"title":"source PR"}')
    staged = tmp_path / "plugin"
    manifest, digest, _ = stage_plugin_bundle(STRATEGY_FILE.parent, staged)
    output = tmp_path / "output"
    job = {
        "io_mode": "mount_v1",
        "profile": "aicoding-rsi@1",
        "stage": "strategy",
        "run_id": "run_host",
        "ref": manifest.ref,
        "plugin_sha256": digest,
        "params": {"agent_backend": "host", "max_tasks": 2, "force_rejudge": True},
        "paths": {
            "shared_dir": str(tmp_path),
            "run_input_dir": str(tmp_path / "input"),
            "work_dir": str(tmp_path / "work"),
            "output_dir": str(output),
            "plugin_dir": str(staged),
        },
        "frozen": {
            "archive_rel_path": "archive",
            "repos": {repo: {"sha": sha, "bundle": bundle.name} for repo in ("ocb", "read-only")},
        },
        "mutation_scope": {"repo_allowlist": ["ocb:docs/*.md"]},
    }
    models = _StubModels(
        {
            "selected": {
                "title": "Document engine behavior",
                "rationale": "Improve the docs",
                "repos": ["ocb"],
                "task_keys": ["agentclaw/W1/D101"],
            }
        }
    )

    async def respond():
        for slot in range(5):
            path = output / f"agent/{slot}.request.json"
            while not path.exists():
                await asyncio.sleep(0.01)
            raw = path.read_bytes()
            call = json.loads(raw)
            data = json.loads(call["input"])
            assert len(call["attachments"]) <= 5
            blobs = {}
            for i, item in enumerate(call["attachments"]):
                content = (output / f"agent/{slot}.files/{i}").read_bytes()
                assert hashlib.sha256(content).hexdigest() == item["sha256"]
                blobs[item["file_name"]] = content.decode()
            evidence = "\n".join(blobs.values())
            assert "tail-marker" not in raw.decode()
            if slot in (0, 4):
                assert len(blobs) == 5 and "evidence-index.txt" in blobs
                for value in (
                    "review detail",
                    "source PR",
                    "original instructions",
                    "tail-marker",
                    "tool_call",
                    "workItemId",
                    "Ticket D101",
                ):
                    assert value in evidence
            if slot < 2:
                assert "workItemId" in evidence and "Judge" in data["prompt"]
                text = "Finding"
            elif slot == 2:
                assert "ocb:docs/*.md" in data["prompt"]
                synthesis = json.loads(blobs["synthesis.json"])
                assert len(synthesis["judgments"]) == (1 if last_judge_timeout else 2)
                assert synthesis["available_repos"] == {"ocb": sha}
                text = json.dumps(models._reply)
            elif slot == 3:
                assert call["role"] == "skill/optimizer"
                assert blobs["source.md"] == "# Docs Index\n"
                text = '{"old":"Docs Index","new":"Engine Guide"}'
            else:
                assert "+# Engine Guide" in blobs["candidate.diff"]
                assert "D101" in evidence and "Finding" not in evidence
                text = '{"approved":true}'
            reply = {"digest": hashlib.sha256(raw).hexdigest(), "content": text}
            if slot == 1 and last_judge_timeout:
                reply = {"digest": reply["digest"], "error": "timeout"}
            path.with_name(f"{slot}.response.json").write_text(json.dumps(reply))

    async def invoke():
        async with asyncio.timeout(18):
            await asyncio.gather(execute_mounted(job), respond())

    asyncio.run(invoke())
    tasks = json.loads((output / "state/analyses/index.json").read_text())["tasks"]
    assert tasks["agentclaw/W1/D101"]["attempt"]["status"] == "completed"
    assert tasks["agentclaw/W1/D102"]["attempt"]["status"] == (
        "failed" if last_judge_timeout else "completed"
    )
    files = json.loads((output / "result.json").read_text())["files"]
    assert "storage/optimizer/source.md" in files and "storage/review.diff" in files
    patches = json.loads((output / "candidate/repo_patches.json").read_text())["patches"]
    assert patches[0]["changed_paths"] == ["docs/README.md"]
    assert patches[0]["base_sha"] == sha
    assert "APPROVED" in (output / "artifacts/review_report.md").read_text()


def test_host_synthesis_retries_only_with_spare_capacity(tmp_path: Path) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    import pytest

    module = _load_strategy_module()
    archive = LocalTaskArchive(_seed_task_archive(tmp_path))
    finding = "长文\n" * 16000 + "end"

    def scenario(calls, replies):
        agent = AsyncMock()
        agent.run.side_effect = [
            SubagentResult(role="agent", exit_status=ExitStatus.COMPLETED, text=text)
            for text in [finding, *replies]
        ]
        ctx = build_context(
            parent=PARENT,
            granted=[*module.REQUIRED_CAPABILITIES, "storage@1"],
            state=LocalStateStore(input_dir=tmp_path / "state", output_dir=tmp_path / "state"),
            experience=archive,
            repos=LocalRepoFactory({}, tmp_path / "work"),
            params={"agent_backend": "host", "max_agent_calls": calls, "max_tasks": 1, "force_rejudge": True},
            subagents=agent,
        )
        return ctx, agent

    invalid = '{"selected": </arg_value>}'
    no_change = '{"selected":null}'
    ctx, agent = scenario(6, [invalid, no_change])
    assert run_once(module.Strategy(), ctx).metrics["candidates_submitted"] == 0
    assert agent.run.await_count == 3
    raw = asyncio.run(ctx.storage.read("output/synthesis.json", limit=200000))
    assert max(map(len, raw.splitlines())) < 50000
    assert "".join(json.loads(raw)["judgments"][0]["text_chunks"]) == finding
    assert agent.run.await_args_list[1].kwargs["files"] == agent.run.await_args_list[2].kwargs["files"]

    ctx, agent = scenario(5, [invalid])
    with pytest.raises(json.JSONDecodeError):
        run_once(module.Strategy(), ctx)
    assert agent.run.await_count == 2
    ctx, agent = scenario(6, ['{"selected":null,"error":"read_failure"}'] * 2)
    with pytest.raises(RuntimeError, match="synthesis"):
        run_once(module.Strategy(), ctx)
    assert agent.run.await_count == 3


def test_host_reserves_review_and_retries_from_evaluation(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock

    module = _load_strategy_module()
    archive = LocalTaskArchive(_seed_task_archive(tmp_path))
    state = LocalStateStore(input_dir=tmp_path / "state", output_dir=tmp_path / "state")
    agent = AsyncMock()
    agent.run.side_effect = [
        SubagentResult(role="agent", exit_status=ExitStatus.COMPLETED, text=text)
        for text in ("finding", '{"selected":null}', "finding", '{"selected":null}', '{"selected":null}')
    ]

    def context():
        return build_context(
            parent=PARENT,
            granted=[*module.REQUIRED_CAPABILITIES, "storage@1"],
            state=state,
            experience=archive,
            repos=LocalRepoFactory({}, tmp_path / "work"),
            params={"agent_backend": "host", "max_agent_calls": 6},
            subagents=agent,
        )

    first = run_once(module.Strategy(), context())
    assert first.metrics["tasks_judged"] == first.metrics["tasks_deferred"] == 1
    second = run_once(module.Strategy(), context())
    assert second.metrics["tasks_judged"] == 1 and second.metrics["tasks_deferred"] == 0
    feedback = tmp_path / "state/evaluations/latest.json"
    feedback.parent.mkdir(parents=True)
    feedback.write_text(json.dumps({"gate": {"verdict": "FAIL", "reasons": ["regression"]}}))
    ctx = context()
    retry = run_once(module.Strategy(), ctx)
    assert retry.metrics["tasks_judged"] == 0
    assert agent.run.await_count == 5
    import asyncio

    payload = json.loads(asyncio.run(ctx.storage.read("output/synthesis.json")))
    assert payload["prior_evaluation"]["gate"]["verdict"] == "FAIL"
    assert "workItemId" in payload["judgments"][0]["text"]

    replay = context()
    replay.params.update(analysis_only=True, force_rejudge=True, max_tasks=1)
    agent.run.side_effect = [SubagentResult(role="agent", exit_status=ExitStatus.COMPLETED, text="replayed")]
    result = run_once(module.Strategy(), replay)
    assert result.metrics["tasks_scanned"] == result.metrics["tasks_judged"] == 1
    assert "D101" in agent.run.await_args.kwargs["prompt"]
    cached = asyncio.run(state.get(module.STATE_KEY))["tasks"]
    assert set(cached) == {"agentclaw/W1/D101", "agentclaw/W1/D102"}
