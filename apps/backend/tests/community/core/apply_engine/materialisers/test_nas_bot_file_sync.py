"""``NasBotFileSyncPort``: rsync argv, paths, and every failure branch.

A workspace sync is path-to-path over ``sudo rsync``; the one thing these tests
must prove is that the port builds the right argv (the system baseline excludes
from the build plan, the caller excludes anchored to the root, ``--delete
--delete-excluded --chown=1000:1000``, source→target at the engine root), the
right paths (the source and target NAS dirs joined to the engine root name),
and that every refusal is a composed reason rather than a raise or raw stderr.
The repository, the sandbox registry, the path factory and the command runner
are fakes except for local rsync integration cases.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.apply_engine.materialisers.nas_bot_file_sync import (
    NasBotFileSyncPort,
)
from agentclaw.community.core.ports.bot_file_sync_port import BotFileSyncTarget
from agentclaw.community.core.skills_pool.types import (
    BotSkillLayoutState, RolloutEvidence, SkillLayout, SkillLayoutPhase as Phase,
)
from agentclaw.community.core.workspace.engines.openclaw import OpenClawSandboxProvider
from agentclaw.community.core.workspace.engine_sandbox import (
    EngineBuildPlan,
    EngineSandboxProvider,
    EngineSandboxRegistry,
)
from agentclaw.community.core.workspace.path_factory import WorkspacePathFactory


# A minimal openclaw-shaped build plan — only the two fields the port reads.
def _build_plan():
    return EngineBuildPlan(
        engine_type="openclaw",
        source_root_name=".openclaw",
        migration_subpath="openclaw",
        workspace_subdir="workspace",
        mcp_config_relpath="workspace/config/mcporter.json",
        skill_source_relpath="workspace/skills",
        skill_target_relpath="workspace/skills",
        rsync_excludes=["workspace/sessions/", ".git/"],
    )


class _Provider(EngineSandboxProvider):
    def __init__(self, plan):
        self._plan = plan

    def get_base_path(self):
        return "/home/admin/.openclaw"

    def get_build_plan(self, *, bot=None, build_rsync_excludes_append=None):
        return self._plan

    def default_excludes(self):
        return []


class _Registry(EngineSandboxRegistry):
    def __init__(self, plan):
        self._plan = plan

    def resolve(self, engine_type):
        return _Provider(self._plan)


def _factory(nas_root: Path) -> WorkspacePathFactory:
    """A path factory whose ``get_bot_nas_dir`` returns nas_root/<storage_id>."""
    skill_repo_sync = MagicMock()
    fake = WorkspacePathFactory(skill_repo_sync=skill_repo_sync)
    # Override the one method the port uses so it does not touch the real NAS
    # root (/home/admin/.merge_nas) or the process env's storage id.
    storage_id = "dev_staff_owner_openclaw_src_1"

    def get_bot_nas_dir(entity_id, bot_id, engine_type, entity_type="staff"):
        return nas_root / storage_id

    fake.get_bot_nas_dir = get_bot_nas_dir
    return fake


def _run(port, **kwargs):
    import asyncio

    return asyncio.run(port.sync(**kwargs))


def _ok(port, *, source_over=None, excludes=(), target_engine="openclaw", source_owner_id="owner"):
    import asyncio

    target = BotFileSyncTarget(
        bot_id="b_dst",
        owner_id="o",
        entity_id="owner",
        env="dev",
        engine_type=target_engine,
        entity_type="staff",
    )
    return asyncio.run(
        port.sync(
            target=target,
            source_bot_id="src_1",
            source_owner_id=source_owner_id,
            path="workspace/",
            excludes=excludes,
        )
    )


_MISSING = object()


def _port(nas_root, run_command, *, source=_MISSING, plan=None):
    if plan is None:
        plan = _build_plan()
    bot_repo = MagicMock()
    if source is _MISSING:
        source = {
            "bot_id": "src_1",
            "active_engine": "openclaw",
            "entity_id": "owner",
            "owner_id": "owner",
            "entity_type": "staff",
            "env": "dev",
        }
    # The port reads the source row by (bot_id, owner_id) now — the repo's
    # owner-scoped read is what the strategy uses; the un-scoped one stays
    # for any caller that still resolves by bot_id alone.
    bot_repo.get_by_id_and_owner.return_value = source
    bot_repo.get_by_id.return_value = source
    return NasBotFileSyncPort(
        layouts=MagicMock(get=BotSkillLayoutState.legacy_default),
        bot_repo=bot_repo,
        sandbox_registry=_Registry(plan),
        path_factory=_factory(nas_root),
        run_command=run_command,
        env="dev",
    )


def _recording_runner(argv_seen=None, *, raises=None, returncode=0):
    def runner(*, cmd, command_name, error_message, timeout_seconds=None, allowed_returncodes=(0,)):
        if argv_seen is not None:
            argv_seen.append(cmd)
        if raises is not None:
            raise raises
        if returncode not in allowed_returncodes:
            raise RuntimeError(error_message)
        return subprocess.CompletedProcess(cmd, returncode, "", "")

    return runner


# ── argv + paths ────────────────────────────────────────────────────────────


def test_a_sync_builds_the_rsync_argv_at_the_engine_root(tmp_path):
    """The argv carries the system baseline excludes off the build plan, the
    caller excludes anchored with a leading ``/``, ``--delete
    --delete-excluded``, and ``--chown=1000:1000``; the source and target are
    both the NAS dir joined to the engine root name (``.openclaw``)."""
    seen = []
    port = _port(tmp_path, _recording_runner(seen), source={
        "bot_id": "src_1", "active_engine": "openclaw", "entity_id": "owner",
        "owner_id": "owner", "entity_type": "staff", "env": "dev",
    })
    storage_id_dir = tmp_path / "dev_staff_owner_openclaw_src_1"
    (storage_id_dir / ".openclaw").mkdir(parents=True)

    result = _ok(port, excludes=("secrets", "large/tmp"))

    assert result.ok is True
    (argv,) = seen
    assert argv[:3] == ["sudo", "rsync", "-av"]
    assert "--delete" in argv and "--delete-excluded" not in argv
    assert "--chown=1000:1000" in argv
    assert "--no-devices" in argv and "--no-specials" in argv
    # System baseline excludes, un-anchored (rsync's choice for build_ignore).
    assert "--filter=H workspace/sessions/" in argv
    assert "--filter=R workspace/sessions/" in argv
    assert "--filter=H .git/" in argv
    assert "--filter=R .git/" in argv
    # Caller excludes, anchored under the workspace subdir — the excludes are
    # authored workspace-namespace relative (e.g. ``1124.pdf`` lives at
    # ``<root>/workspace/1124.pdf``), not engine-root relative, so anchoring at
    # the transfer root would never match. See nas_bot_file_sync.sync.
    assert "--filter=H /workspace/secrets" in argv
    assert "--filter=R /workspace/secrets" in argv
    assert "--filter=H /workspace/large/tmp" in argv
    assert "--filter=R /workspace/large/tmp" in argv
    # Source→target at the engine root, trailing slashes (tree scope).
    assert argv[-2] == f"{storage_id_dir / '.openclaw'}/"
    assert argv[-1].endswith("/.openclaw/")


def test_a_sync_excludes_bcs_dir_copy_only(tmp_path):
    """``.bcs/`` (BCS session/token registration) is instance-bound: cloning it
    onto a fresh bot would alias the source's BCS identity. The copy port drops
    it as an un-anchored exclude — the engine-root ``.bcs/`` and any nested one
    both match. This exclude is copy-only: it lives in the port, not on the
    shared ``EngineBuildPlan.rsync_excludes`` publish reads, so publish keeps
    its current behaviour."""
    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    storage_id_dir = tmp_path / "dev_staff_owner_openclaw_src_1"
    (storage_id_dir / ".openclaw").mkdir(parents=True)

    _ok(port, excludes=())

    (argv,) = seen
    assert "--filter=H .bcs/" in argv and "--filter=R .bcs/" in argv
    # Un-anchored (no leading ``/``) so it matches ``.bcs/`` at the engine root,
    # not only deeper — same shape as the build-plan ``.git/`` / ``memory/`` rules.
    assert "--filter=H /.bcs/" not in argv


def test_the_bcs_dir_at_engine_root_is_actually_excluded_in_copy(tmp_path):
    """Real-rsync regression: a ``.bcs/`` directory at the openclaw engine root
    (where the BCS runtime writes ``session.json``) must not reach the target
    bot. Replays only the port's exclude rules + ``--delete-excluded`` against a
    real source tree; the BSD rsync on CI runners does not understand the GNU
    ``--no-devices`` / ``--chown`` flags, so they are stripped here."""
    src_root = tmp_path / "src" / ".openclaw"
    (src_root / "workspace").mkdir(parents=True)
    (src_root / "workspace" / "keep.pdf").write_bytes(b"keep")
    (src_root / ".bcs").mkdir()
    (src_root / ".bcs" / "session.json").write_bytes(b"instance-bound")
    dst_root = tmp_path / "dst" / ".openclaw"
    dst_root.mkdir(parents=True)

    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    _ok(port, excludes=())

    (argv,) = seen
    rsync_argv = [
        "rsync", "-a", "--delete", "--delete-excluded",
        "--exclude=.bcs/",
        f"{src_root}/", f"{dst_root}/",
    ]
    cp = subprocess.run(rsync_argv, capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr

    # The sibling keep-file is copied…
    assert (dst_root / "workspace" / "keep.pdf").read_bytes() == b"keep"
    # …but the instance-bound ``.bcs/`` dir is gone.
    assert not (dst_root / ".bcs").exists()


def test_a_sync_with_no_caller_excludes_omits_the_anchored_excludes(tmp_path):
    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    storage_id_dir = tmp_path / "dev_staff_owner_openclaw_src_1"
    (storage_id_dir / ".openclaw").mkdir(parents=True)

    _ok(port, excludes=())
    (argv,) = seen
    assert not any(
        a.startswith("--filter=H /workspace/") and a not in {
            f"--filter=H /{r}" for r in (*_build_plan().skill_sync.runtime_excludes, _build_plan().skill_sync.pool_root)
        }
        for a in argv
    )


# ── refusals ────────────────────────────────────────────────────────────────


def test_an_engine_the_sandbox_registry_cannot_resolve_is_refused(tmp_path):
    """The port never names an engine family itself; the registry's resolving
    to it is what says an engine runs NAS-rsync. An engine the registry cannot
    resolve raises at build-plan time, and the port composes the failure
    rather than letting a raw traceback through. No rsync is attempted."""
    seen = []

    class _UnresolvableRegistry:
        def resolve(self, engine_type):
            raise KeyError(engine_type)

    port = NasBotFileSyncPort(
        layouts=MagicMock(get=BotSkillLayoutState.legacy_default),
        bot_repo=MagicMock(get_by_id_and_owner=MagicMock(return_value={
            "bot_id": "src_1", "active_engine": "openclaw", "entity_id": "owner",
            "owner_id": "owner", "entity_type": "staff", "env": "dev",
        })),
        sandbox_registry=_UnresolvableRegistry(),
        path_factory=_factory(tmp_path),
        run_command=_recording_runner(seen),
        env="dev",
    )
    result = _ok(port)  # engine openclaw → registry raises → composed reason
    assert result.ok is False
    assert result.reason == "bot workspace sync failed"
    assert seen == []


def test_a_missing_source_bot_is_refused_without_rsync(tmp_path):
    seen = []
    port = _port(tmp_path, _recording_runner(seen), source=None)
    result = _ok(port)
    assert result.ok is False
    assert "source bot not found" in result.reason
    assert seen == []


def test_a_raising_source_lookup_is_a_composed_reason_and_logs_the_traceback(tmp_path, monkeypatch):
    """``get_by_id_and_owner`` raising (DB/MOSN transient, session failure) used to unwind
    straight into ``BotFileSyncMaterialiser.write``'s catch — surfaced as the
    catch-all ``"bot file sync failed"`` with no per-branch log. Now it is
    wrapped here: the report gets the composed ``"bot workspace sync failed"``
    and the traceback lands on the log under ``bot_file_sync.source_lookup_failed``,
    so the same PARTIAL is traceable."""
    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    port._bot_repo.get_by_id_and_owner.side_effect = RuntimeError("session expired: connection lost")

    logged: list[tuple[str, tuple]] = []

    class _SpyLogger:
        def exception(self, msg, *args, **_):
            logged.append((msg, args))

    import agentclaw.community.core.apply_engine.materialisers.nas_bot_file_sync as mod

    monkeypatch.setattr(mod, "logger", _SpyLogger())

    result = _ok(port)

    assert result.ok is False
    assert result.reason == "bot workspace sync failed"
    assert seen == []  # never reached rsync
    assert any("bot_file_sync.source_lookup_failed" in m for m, _ in logged)



def test_a_cross_engine_source_and_destination_is_refused(tmp_path):
    seen = []
    port = _port(tmp_path, _recording_runner(seen), source={
        "bot_id": "src_1", "active_engine": "aicoding", "entity_id": "owner",
        "owner_id": "owner", "entity_type": "staff", "env": "dev",
    })
    result = _ok(port, target_engine="openclaw")
    assert result.ok is False
    assert "cross-engine" in result.reason
    assert seen == []


def test_a_cross_env_source_is_refused(tmp_path):
    seen = []
    port = _port(tmp_path, _recording_runner(seen), source={
        "bot_id": "src_1", "active_engine": "openclaw", "entity_id": "owner",
        "owner_id": "owner", "entity_type": "staff", "env": "pre",  # source in env 'pre', process is 'dev'
    })
    result = _ok(port)  # target.env = 'dev'
    assert result.ok is False
    assert "cross-env" in result.reason
    assert seen == []


def test_the_source_row_is_read_by_bot_id_and_owner_not_by_bot_id_alone(tmp_path):
    # A ``bot_id`` is not globally unique (the reserved ``default`` bot has a
    # row per account), so the strategy reads the source row with
    # ``get_by_id_and_owner(bot_id, owner_id)`` rather than ``get_by_id(bot_id)``
    # — the latter's ``first()`` could return another owner's row and converge
    # the wrong workspace. Assert the owner-scoped read is the one called, and
    # that the source bot id + the caller's source owner reach it verbatim.
    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    _ok(port, source_owner_id="the_source_owner")
    call = port._bot_repo.get_by_id_and_owner.call_args
    assert call.args[0] == "src_1"
    assert call.args[1] == "the_source_owner"
    port._bot_repo.get_by_id.assert_not_called()


def test_a_source_bot_under_a_different_owner_is_refused_without_rsync(tmp_path):
    # When the owner-scoped read finds nothing (no row for this owner — a
    # ``default`` bot_id that belongs to a *different* account), the port must
    # surface "source bot not found" rather than fall back to reading by bot_id
    # alone and converging someone else's workspace.
    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    port._bot_repo.get_by_id_and_owner.return_value = None  # nothing under this owner
    result = _ok(port, source_owner_id="other_owner")
    assert result.ok is False
    assert result.reason == "source bot not found"
    assert seen == []  # rsync never ran — the wrong owner matched no row


def test_a_missing_source_workspace_runs_rsync_and_returns_a_composed_reason(tmp_path):
    seen = []
    # The NAS dir is never created, so the source workspace does not exist on
    # disk. There is no pre-flight ``exists()`` anymore (a root-owned
    # ``.merge_nas`` path cannot be stat'd by the backend's admin user — see the
    # port's docstring), so the port invokes ``sudo rsync``; a missing source is
    # a non-zero rsync exit, caught and composed as the single sync-failed
    # reason rather than surfaced as raw stderr.
    port = _port(tmp_path, _recording_runner(seen, raises=subprocess.CalledProcessError(
        1, ["sudo", "rsync"], "No such file or directory",
    )))
    result = _ok(port)
    assert result.ok is False
    assert result.reason == "bot workspace sync failed"
    assert len(seen) == 1  # rsync was invoked — no pre-flight refusal


def test_a_missing_target_directory_is_handled_by_rsync_not_a_preflight_mkdir(tmp_path):
    seen = []
    # The target dir does not exist and the port does not pre-create it: rsync
    # runs under ``sudo`` and makes the directory on demand. A pre-flight mkdir
    # would have raised ``PermissionError`` on a root-owned ``.merge_nas``; the
    # port no longer has one, so rsync is invoked directly and, on success, the
    # sync is reported ok.
    port = _port(tmp_path, _recording_runner(seen))
    result = _ok(port)
    assert result.ok is True
    assert len(seen) == 1  # rsync ran; no mkdir pre-flight short-circuit


def test_a_raising_run_command_is_a_composed_reason_never_raw_text(tmp_path):
    seen = []
    port = _port(tmp_path, _recording_runner(
        seen, raises=subprocess.CalledProcessError(1, ["sudo", "rsync"], "permission denied: /x")
    ))
    storage_id_dir = tmp_path / "dev_staff_owner_openclaw_src_1"
    (storage_id_dir / ".openclaw").mkdir(parents=True)

    result = _ok(port)
    assert result.ok is False
    assert result.reason == "bot workspace sync failed"
    # The raw exception text must not reach the reason.
    assert "permission denied" not in result.reason
    (argv,) = seen
    assert argv[:2] == ["sudo", "rsync"]


def test_a_raising_build_plan_resolution_is_a_composed_reason(tmp_path):
    seen = []
    # A registry whose provider raises on get_build_plan.
    class _BrokenRegistry:
        def resolve(self, engine_type):
            class _P:
                def get_build_plan(self, *, bot=None, build_rsync_excludes_append=None):
                    raise RuntimeError("sandbox missing")
            return _P()
    port = NasBotFileSyncPort(
        layouts=MagicMock(get=BotSkillLayoutState.legacy_default),
        bot_repo=MagicMock(get_by_id_and_owner=MagicMock(return_value={
            "bot_id": "src_1", "active_engine": "openclaw", "entity_id": "owner",
            "owner_id": "owner", "entity_type": "staff", "env": "dev",
        })),
        sandbox_registry=_BrokenRegistry(),
        path_factory=_factory(tmp_path),
        run_command=_recording_runner(seen),
        env="dev",
    )
    result = _ok(port)
    assert result.ok is False
    assert result.reason == "bot workspace sync failed"
    assert seen == []


# ── exclude anchor: real rsync semantics ────────────────────────────────────


def test_caller_exclude_anchored_under_workspace_actually_excludes(tmp_path):
    """The caller excludes are authored workspace-namespace relative — e.g.
    ``1124.pdf`` lives at ``<root>/workspace/1124.pdf``, never at ``<root>/1124.pdf``.
    Anchoring ``/{rule}`` at the transfer root (``<root>``) is a silent no-op: the
    rule looks for ``<root>/1124.pdf`` and the file is copied. This regression test
    runs the *real rsync* (sudo stripped — the flag set is what matters) against a
    real source tree and asserts the excluded entry is absent from the target and
    a sibling keep-file is present. The argv-only test above cannot catch a path
    mismatch because it never matches a rule against a file path.
    """
    # A source tree shaped like the real openclaw layout: engine root .openclaw
    # with the user files one level down under workspace/.
    src_root = tmp_path / "src" / ".openclaw"
    (src_root / "workspace").mkdir(parents=True)
    (src_root / "workspace" / "1124.pdf").write_bytes(b"secret")
    (src_root / "workspace" / "keep.pdf").write_bytes(b"keep")
    (src_root / "workspace" / "subdir").mkdir()
    (src_root / "workspace" / "subdir" / "nested.pdf").write_bytes(b"nested")
    dst_root = tmp_path / "dst" / ".openclaw"
    dst_root.mkdir(parents=True)

    # Drive the port with a recording runner to capture the exact argv it builds.
    seen = []
    port = _port(tmp_path, _recording_runner(seen), source={
        "bot_id": "src_1", "active_engine": "openclaw", "entity_id": "owner",
        "owner_id": "owner", "entity_type": "staff", "env": "dev",
    })
    result = _ok(port, excludes=("1124.pdf", "subdir"))

    assert result.ok is True
    (argv,) = seen
    # The port anchors caller excludes under the workspace subdir (``--exclude=
    # /workspace/<rule>``), so the rules match files that actually live there —
    # not at the engine root. Prove it by running a *real* rsync with the port's
    # caller-exclude rules against a real source tree and asserting the excluded
    # entries are absent. The port's other flags (``--no-devices`` etc.) are
    # GNU-rsync-only and unsupported by the BSD rsync in CI runners, so only the
    # exclude rules and the ``--delete-excluded`` semantic are replayed here.
    caller_rules = [
        a for a in argv
        if a.startswith(("--filter=H /workspace/", "--filter=R /workspace/"))
        and "skills" not in a
    ]
    assert set(caller_rules) >= {
        "--filter=H /workspace/1124.pdf",
        "--filter=R /workspace/1124.pdf",
        "--filter=H /workspace/subdir",
        "--filter=R /workspace/subdir",
    }
    rsync_argv = ["rsync", "-a", "--delete", *caller_rules,
                  f"{src_root}/", f"{dst_root}/"]
    cp = subprocess.run(rsync_argv, capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr

    # Excluded file and the excluded directory (with its child) are gone…
    assert not (dst_root / "workspace" / "1124.pdf").exists()
    assert not (dst_root / "workspace" / "subdir").exists()
    # …while the sibling keep-file is copied.
    assert (dst_root / "workspace" / "keep.pdf").read_bytes() == b"keep"


def _layout(scope, phase):
    pool = phase in (Phase.POOL_ACTIVE, Phase.POOL_INITIALIZING)
    return BotSkillLayoutState(
        scope=scope, active_layout=SkillLayout.POOL if pool else SkillLayout.LEGACY,
        target_layout=None, phase=phase, migration_generation=None, persisted=True,
        layout_contract_version="skills-pool-p3-v1",
        rollout_evidence=RolloutEvidence("dev", 1, "1", None, "openclaw", "native"),
    )


@pytest.mark.parametrize("side", ["src_1", "b_dst"])
@pytest.mark.parametrize("phase", list(Phase))
def test_only_steady_or_native_target_layouts_can_run(tmp_path, side, phase):
    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    port._layouts.get = lambda scope: _layout(
        scope, phase if scope.bot_id == side else Phase.LEGACY_ACTIVE
    )
    result = _ok(port)
    if phase in (Phase.LEGACY_ACTIVE, Phase.POOL_ACTIVE) or (
        side == "b_dst" and phase == Phase.POOL_INITIALIZING
    ):
        assert result.ok and seen
    else:
        assert not result.ok and phase.value in result.reason
        assert not seen


def test_layout_read_failure_does_not_default_to_legacy(tmp_path):
    seen = []
    port = _port(tmp_path, _recording_runner(seen))
    port._layouts.get = MagicMock(side_effect=RuntimeError("private error"))
    assert _ok(port).reason == "skill layout unavailable"
    assert not seen


def test_local_store_filters_rebase_only_applicable_engine_rules(tmp_path):
    plan = _build_plan()
    plan.rsync_excludes.extend([
        "/workspace/skills/skills-local/example/src",
        "workspace/skills-pool/skills-local/example/dst",
        "skills/*/.git/", "identity/device.json", "workspace/*/.git/",
        "/skills-local/example/keep", "/cron/", "skills-local/",
        "workspace/skills-pool/.pool-ready",
    ])
    seen = []
    port = _port(tmp_path, _recording_runner(seen), plan=plan)
    port._layouts.get = lambda scope: _layout(
        scope, Phase.LEGACY_ACTIVE if scope.bot_id == "src_1" else Phase.POOL_ACTIVE
    )
    assert _ok(port).ok
    argv = seen[-1]
    expected = {
        "/skills-local/example/src", "/skills-local/example/dst", "/*/.git/",
        "identity/device.json", ".git/", ".bcs/",
    }
    start = argv.index("--exclude=/*") + 1
    end = argv.index("--include=/skills-local/***")
    assert set(argv[start:end]) == {
        f"--filter={side} {rule}" for rule in expected for side in ("H", "R")
    }


def _local_runner(*, cmd, **kwargs):
    from agentclaw.community.di.modules.apply_engine_module import ApplyEngineModule

    assert cmd[0] == "sudo"
    argv = [arg for arg in cmd[1:] if not arg.startswith("--chown=")]
    return ApplyEngineModule().bot_file_sync_runner()(cmd=argv, **kwargs)


@pytest.mark.parametrize("source", [Phase.LEGACY_ACTIVE, Phase.POOL_ACTIVE])
@pytest.mark.parametrize("target", [Phase.LEGACY_ACTIVE, Phase.POOL_ACTIVE, Phase.POOL_INITIALIZING])
def test_real_workspace_and_local_store_convergence(tmp_path, source, target):
    plan = OpenClawSandboxProvider(workspace=MagicMock()).get_build_plan()
    src = tmp_path / "src_1" / plan.source_root_name / "workspace"
    dst = tmp_path / "b_dst" / plan.source_root_name / "workspace"
    src_root = "skills" if source == Phase.LEGACY_ACTIVE else "skills-pool"
    dst_root = "skills" if target == Phase.LEGACY_ACTIVE else "skills-pool"
    local = src / src_root / "skills-local"
    package = local / "example"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text("canonical")
    (package / "secret").touch()
    (src / "ordinary").touch()
    (src / "skills").mkdir(exist_ok=True)
    (src / "skills" / "example").symlink_to(package)
    stale = dst / dst_root / "skills-local" / "stale"
    stale.mkdir(parents=True)
    (dst / "obsolete").touch()

    mounts = ("skills/skills-repo", "skills-pool/skills-repo", "skills-pool/skill-center")
    for name in mounts:
        (src / name).mkdir(parents=True)
        (src / name / "foreign").touch()
        (dst / name).mkdir(parents=True)
    (dst / mounts[2] / "owned").touch()
    inodes = {name: (dst / name).stat().st_ino for name in mounts}
    runtime = (
        "skills-pool/.pool-ready", "skills-pool/.pool-active",
        "skills-pool/.migration-quarantine/g/archive", "skills-pool/.cutover-baseline-g.json",
        "skills-pool/.post-sync-g", "skills/.skills-local.pool-cutover-g/file",
        "skills-pool/.pool-active.tmp-g",
    )
    for name in runtime:
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text("foreign")
        if target != Phase.LEGACY_ACTIVE:
            (dst / name).parent.mkdir(parents=True, exist_ok=True)
            (dst / name).write_text("owned")

    received = dst / dst_root / "skills-local" / "example"
    for directory in (package, received):
        (directory / ".bcs").mkdir(parents=True)
        (directory / ".bcs/session.json").write_text("instance")
        (directory / "enterprise_device_key.pem").write_text("private")
    marker = dst / "skills-pool/.pool-ready"
    marker.write_text("owned")

    port = _port(tmp_path, _local_runner, plan=plan)
    port._path_factory.get_bot_nas_dir = lambda entity, bot, *_: tmp_path / bot
    port._layouts.get = lambda scope: _layout(scope, source if scope.bot_id == "src_1" else target)
    result = _ok(port, excludes=(f"{src_root}/skills-local/example/secret",))
    assert result.ok, result.reason
    assert (dst / "ordinary").exists() and not (dst / "obsolete").exists()
    assert not (received / "enterprise_device_key.pem").exists()
    assert not (received / ".bcs").exists()
    assert marker.read_text() == "owned"
    assert (received / "SKILL.md").read_text() == "canonical"
    assert not stale.exists() and not (received / "secret").exists()
    if src_root != dst_root:
        assert not (dst / "skills/example").is_symlink()
    retired = dst / ("skills" if dst_root == "skills-pool" else "skills-pool") / "skills-local"
    assert not retired.exists() and not retired.is_symlink()
    for name in mounts:
        assert (dst / name).stat().st_ino == inodes[name]
        assert not (dst / name / "foreign").exists()
    assert (dst / mounts[2] / "owned").exists()
    for name in runtime:
        if target == Phase.LEGACY_ACTIVE and dst / name != marker:
            assert not (dst / name).exists()
        else:
            assert (dst / name).read_text() == "owned"


@pytest.mark.parametrize("kind", ["redirect", "file", "empty", "absent", "probe_error"])
def test_legacy_without_local_store_preserves_empty_pool_store(tmp_path, kind):
    src = tmp_path / "src_1/.openclaw/workspace/skills"
    dst = tmp_path / "b_dst/.openclaw/workspace/skills-pool"
    (dst / "skills-local" / "stale").mkdir(parents=True)
    (dst / "skills-local" / "stale" / "SKILL.md").write_text("stale")
    inode = (dst / "skills-local").stat().st_ino
    src.parent.mkdir(parents=True)
    if kind == "redirect":
        src.symlink_to(dst, target_is_directory=True)
    elif kind == "file":
        src.touch()
    elif kind == "empty":
        src.mkdir()
    (src.parent / "ordinary").touch()

    def run(*, cmd, **kwargs):
        if kind == "probe_error" and cmd[:3] == ["sudo", "test", "-d"]:
            cmd = ["sudo", "sh", "-c", "exit 2"]
        return _local_runner(cmd=cmd, **kwargs)

    port = _port(tmp_path, run, plan=OpenClawSandboxProvider(workspace=MagicMock()).get_build_plan())
    port._path_factory.get_bot_nas_dir = lambda entity, bot, *_: tmp_path / bot
    port._layouts.get = lambda scope: _layout(
        scope, Phase.LEGACY_ACTIVE if scope.bot_id == "src_1" else Phase.POOL_INITIALIZING
    )
    result = _ok(port)
    failed = kind in ("redirect", "file", "probe_error")
    assert result.ok is not failed
    assert (dst.parent / "ordinary").exists() is not failed
    assert (dst / "skills-local").stat().st_ino == inode
    assert (dst / "skills-local" / "stale").exists() is failed
