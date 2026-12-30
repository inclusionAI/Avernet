"""Unit tests for StrategyContext v2 models, capabilities, manifest, and local providers."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from avernet_evolution.core.evolution_strategy import (
    Budget,
    BudgetExhausted,
    Candidate,
    CapabilityNotGranted,
    ExitStatus,
    LocalArtifacts,
    LocalRepoFactory,
    LocalStateStore,
    LocalSubagentRunner,
    LocalTaskArchive,
    RepoMutationScope,
    RepoPatch,
    StaticRevision,
    SubagentResult,
    build_context,
    candidate_id_of,
)
from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest
from avernet_evolution.strategy_release import descriptor

PARENT = StaticRevision(id="sha256:" + "a" * 64, seq="r1", files={"persona/SOUL.md": "# Title\n"})
SHA_A = "a" * 40


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _init_sample_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "dev")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "user.name", "Test")
    (path / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (path / "docs").mkdir()
    (path / "docs/README.md").write_text("# Docs\n", encoding="utf-8")
    (path / ".github").mkdir()
    (path / ".github/ci.yml").write_text("name: ci\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "init")
    return _git(path, "rev-parse", "HEAD")


def test_repo_mutation_scope_allowlist_and_pins() -> None:
    scope = RepoMutationScope(
        allowlist=("ocb:docs/**", "ocb:**/README.md", "ocb:AGENTS.md"),
        pins=("*:.github/**", "ocb:docs/arch/**"),
    )
    assert scope.permits("ocb", "AGENTS.md")
    assert scope.permits("ocb", "README.md")
    assert scope.permits("ocb", "apps/backend/README.md")
    assert scope.permits("ocb", "docs/guide/matrix.md")
    assert not scope.permits("ocb", "docs/arch/rules.md")
    assert not scope.permits("ocb", ".github/workflows/ci.yml")
    assert not scope.permits("avernet", "docs/guide.md")
    with pytest.raises(ValueError, match="invalid segments"):
        scope.permits("ocb", "../secrets.txt")


def test_candidate_supports_repo_patches_and_hashes_deterministically() -> None:
    rp = RepoPatch(
        repo="ocb",
        base_sha=SHA_A,
        unified_diff="--- a/AGENTS.md\n+++ b/AGENTS.md\n@@ -1 +1,2 @@\n # Agents\n+note\n",
        changed_paths=("AGENTS.md",),
        rationale="Add routing note",
        evidence=("task:agentclaw/W1/T1",),
    )
    cand = Candidate(
        repo_patches=(rp,),
        scope_mode="repo_scoped",
        rationale="Add routing note",
        evidence=("task:agentclaw/W1/T1",),
    )
    cid1 = candidate_id_of(cand)
    cid2 = candidate_id_of(cand)
    assert cid1 == cid2
    assert cid1.startswith("sha256:")

    with pytest.raises(ValueError, match="GenomePatch or at least one RepoPatch"):
        Candidate(rationale="empty", evidence=())
    with pytest.raises(ValueError, match="must match repo_patch.rationale"):
        Candidate(repo_patches=(rp,), rationale="mismatch", evidence=("task:agentclaw/W1/T1",))


def test_aicoding_strategy_manifest_validates_for_release() -> None:
    manifest_path = (
        Path(__file__).resolve().parents[3] / "examples/image-strategies/aicoding-rsi/strategy.json"
    )
    manifest = StrategyImageManifest.model_validate_json(manifest_path.read_bytes())
    release = descriptor(
        manifest,
        "registry.example.test/plugins/aicoding-rsi@sha256:" + "b" * 64,
        "c" * 40,
    )
    assert release["kind"] == "strategy"
    assert set(release["registration"]["needs"]) == {
        "candidates@1",
        "models@1",
        "state.kv@1",
        "storage@1",
        "experience.tasks@1",
        "repos.readonly@1",
        "agents.isolated@1",
    }


def test_ungranted_and_unprovided_v2_capabilities() -> None:
    ungranted = build_context(parent=PARENT, granted=[])
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ungranted.storage.read("input/a"))
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ungranted.state.get("analyses/index"))
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ungranted.experience.list_tasks())
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ungranted.repos.list_repos())
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ungranted.subagents.run(role="judge", prompt="hi"))

    granted_only = build_context(
        parent=PARENT,
        granted=["state.kv@1", "experience.tasks@1", "repos.readonly@1", "agents.isolated@1"],
    )
    with pytest.raises(NotImplementedError):
        asyncio.run(granted_only.state.get("analyses/index"))
    with pytest.raises(NotImplementedError):
        asyncio.run(granted_only.experience.list_tasks())
    with pytest.raises(NotImplementedError):
        asyncio.run(granted_only.repos.list_repos())
    with pytest.raises(NotImplementedError):
        asyncio.run(granted_only.subagents.run(role="judge", prompt="hi"))


def test_local_state_and_artifacts_disk_persistence_and_traversal_guard(tmp_path: Path) -> None:
    in_dir = tmp_path / "in_state"
    out_dir = tmp_path / "out_state"
    in_dir.mkdir()
    (in_dir / "analyses").mkdir()
    (in_dir / "analyses/index.json").write_text('{"tasks": {"a": 1}}\n', encoding="utf-8")

    store = LocalStateStore(input_dir=in_dir, output_dir=out_dir)
    assert asyncio.run(store.get("analyses/index")) == {"tasks": {"a": 1}}
    asyncio.run(store.put("analyses/index", {"tasks": {"a": 2}}))
    assert json.loads((out_dir / "analyses/index.json").read_text(encoding="utf-8")) == {"tasks": {"a": 2}}
    with pytest.raises(ValueError, match="path traversal"):
        asyncio.run(store.put("../escape", {"bad": True}))

    art_dir = tmp_path / "out_art"
    artifacts = LocalArtifacts(output_dir=art_dir)
    asyncio.run(artifacts.put("judge/task1.md", b"# Judge\n"))
    assert (art_dir / "judge/task1.md").read_bytes() == b"# Judge\n"
    with pytest.raises(ValueError, match="path traversal"):
        asyncio.run(artifacts.put("../escape.md", b"x"))


def test_local_repo_factory_bundle_checkout_and_scope_enforcement(tmp_path: Path) -> None:
    origin = tmp_path / "origin_ocb"
    base_sha = _init_sample_repo(origin)
    bundle = tmp_path / f"ocb-{base_sha}.bundle"
    _git(origin, "bundle", "create", str(bundle), "HEAD")

    scope = RepoMutationScope(allowlist=("ocb:docs/**", "ocb:AGENTS.md"), pins=("*:.github/**",))
    factory = LocalRepoFactory({"ocb": (base_sha, bundle)}, tmp_path / "work", scope=scope)
    assert asyncio.run(factory.list_repos()) == {"ocb": base_sha}

    ws = asyncio.run(factory.checkout("ocb", key="opt"))
    ws_same = asyncio.run(factory.checkout("ocb", key="opt"))
    assert ws is ws_same
    assert ws.base_sha == base_sha

    # Edit existing file + add brand-new file inside allowlist
    (ws.root / "AGENTS.md").write_text("# Agents\n- Check matrix\n", encoding="utf-8")
    (ws.root / "docs/engine-matrix.md").write_text("| Engine | Mode |\n", encoding="utf-8")
    patch = asyncio.run(ws.to_patch(rationale="Add engine matrix", evidence=("task:a/w/1",)))
    assert patch.changed_paths == ("AGENTS.md", "docs/engine-matrix.md")
    assert "engine-matrix.md" in patch.unified_diff
    assert patch.bundle_sha256 is not None

    # Touching a pinned file must fail closed
    (ws.root / ".github/ci.yml").write_text("name: weakened\n", encoding="utf-8")
    with pytest.raises(ValueError, match="outside authorized RepoMutationScope"):
        asyncio.run(ws.to_patch(rationale="bad edit", evidence=("task:a/w/1",)))


def test_local_subagent_runner_charges_budget() -> None:
    ctx = build_context(parent=PARENT, budget=Budget(max_usd=1.0, max_wall_clock_s=60))

    async def handler(
        role: str, prompt: str, workdir: Path | None, read_only: bool, max_turns: int
    ) -> SubagentResult:
        return SubagentResult(role=role, exit_status=ExitStatus.COMPLETED, text="ok", turns=2, cost_usd=0.6)

    runner = LocalSubagentRunner(handler, budget=ctx.budget)
    asyncio.run(runner.run(role="judge", prompt="p1", read_only=True))
    assert len(runner.calls) == 1
    assert ctx.budget.remaining().spent_usd == pytest.approx(0.6)
    with pytest.raises(BudgetExhausted):
        asyncio.run(runner.run(role="judge", prompt="p2", read_only=True))


def test_mounted_tree_includes_unindexed_files_without_falling_back_to_parent(tmp_path: Path) -> None:
    archive = LocalTaskArchive(tmp_path)
    with pytest.raises(ValueError, match="unsafe task tree"):
        archive.task_tree()
    outside = tmp_path / "other"
    outside.mkdir()
    root = tmp_path / "tasks"
    root.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe task tree"):
        archive.task_tree()
    root.unlink()
    root.mkdir()
    (root / "README.md").write_text("context")
    assert asyncio.run(archive.list_tasks()) == []
    assert (archive.task_tree() / "README.md").read_text() == "context"


def test_local_task_archive_lazy_reads_and_fingerprint_stability(tmp_path: Path) -> None:
    task_dir = tmp_path / "tasks/agentclaw/W1/D1"
    task_dir.mkdir(parents=True)
    (task_dir / "task.json").write_text(
        json.dumps(
            {
                "app": "agentclaw",
                "space_id": "W1",
                "dima_id": "D1",
                "title": "Demo",
                "current": {"status": "Closed", "terminal_review_eligible": True},
                "prs": [],
                "sessions": [],
            }
        ),
        encoding="utf-8",
    )
    (task_dir / "dima.json").write_text('{"comments": ["v1"]}\n', encoding="utf-8")

    archive = LocalTaskArchive(tmp_path)
    first = asyncio.run(archive.list_tasks())
    assert len(first) == 1
    fp1 = first[0].evidence_fingerprint
    assert asyncio.run(archive.read_file("agentclaw/W1/D1", "dima.json")) == b'{"comments": ["v1"]}\n'

    # Updating dima.json changes fingerprint
    (task_dir / "dima.json").write_text('{"comments": ["v1", "engineer feedback"]}\n', encoding="utf-8")
    second = asyncio.run(archive.list_tasks())
    assert second[0].evidence_fingerprint != fp1
    with pytest.raises(ValueError, match="path traversal"):
        asyncio.run(archive.read_file("agentclaw/W1/D1", "../secret.txt"))


def test_independent_patch_preserves_crlf_and_empty_files_across_rounds(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    _init_sample_repo(origin)
    _git(origin, "config", "core.autocrlf", "false")
    (origin / "docs/old").touch()
    (origin / "docs/README.md").write_bytes(b"old\r\n")
    _git(origin, "add", "docs")
    _git(origin, "commit", "-m", "initial bytes")
    sha = _git(origin, "rev-parse", "HEAD")
    scope = RepoMutationScope(allowlist=("demo:docs/**",), independent=True)
    sources = {"demo": (sha, origin)}
    first = LocalRepoFactory(sources, tmp_path / "first", scope=scope)
    ws = asyncio.run(first.checkout("demo", key="one"))
    (ws.root / "docs/old").unlink()
    (ws.root / "docs/__init__.py").touch()
    (ws.root / "docs/README.md").write_bytes(b"new\r\n")
    patch = asyncio.run(ws.to_patch(rationale="edit"))
    assert patch.changed_paths == ("docs/README.md", "docs/__init__.py", "docs/old")
    assert "-old\r\n+new\r\n" in patch.unified_diff
    second = LocalRepoFactory(
        sources, tmp_path / "second", scope=scope, inherited={"demo": patch.unified_diff}
    )
    resumed = asyncio.run(second.checkout("demo", key="two"))
    assert (resumed.root / "docs/README.md").read_bytes() == b"new\r\n"
    assert (resumed.root / "docs/__init__.py").read_bytes() == b""
    assert not (resumed.root / "docs/old").exists()


def test_independent_mode_change_is_rejected_before_submission(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    sha = _init_sample_repo(origin)
    scope = RepoMutationScope(allowlist=("demo:docs/**",), independent=True)
    factory = LocalRepoFactory({"demo": (sha, origin)}, tmp_path / "work", scope=scope)
    ws = asyncio.run(factory.checkout("demo", key="one"))
    _git(ws.root, "config", "core.filemode", "true")
    (ws.root / "docs/README.md").chmod(0o755)
    with pytest.raises(ValueError, match="file mode"):
        asyncio.run(ws.to_patch(rationale="chmod"))
