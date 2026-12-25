"""Control decisions work without HTTP, OSS, credentials or a live executor."""

from unittest.mock import Mock

import pytest

from agentclaw.community.core.evolution_runs.control.policy import MountedPolicy
from agentclaw.community.core.evolution_runs.control.protocols import (
    Actor,
    Failure,
    MountRuntime,
    Rejected,
    ReleaseStore,
    RsiControl,
)
from agentclaw.community.core.evolution_runs.control.releases import Release
from agentclaw.community.core.evolution_runs.control.service import Service
from agentclaw.community.core.evolution_runs.control.submissions import evaluation

PROMPT = "repo-test"
FULL, SMOKE = "full", "smoke"
OWNER = Actor("example", "owner")


def policy():
    return MountedPolicy(
        enabled=True,
        operators=frozenset({"owner", "reader"}),
        publishers=frozenset({"owner"}),
        scopes={"repo": "sample-repo", "bot": "sample-bot"},
        protocols={"repo": PROMPT, "bot": "goal"},
        templates={"repo": "examples/repo@1.0.0", "bot": "examples/goal@1.0.0"},
        mount_profiles={"repo": "sample", "bot": "goal"},
        profiles={
            name: {
                "kind": "repo",
                "timeout_s": limit,
                "total": count,
                "evaluator_ref": "demo/eval@1.0.0",
                "conditions_sha256": "a" * 64,
            }
            for name, limit, count in [(FULL, 86400, 5), (SMOKE, 7200, 1)]
        },
        approval_profiles={"repo": FULL},
        template_pins={},
        allowed_refs=frozenset({"main"}),
        repository="demo",
        validate_scope=lambda rules: None,
        bot_targets={},
        bot_target_path="persona/SOUL.md",
        strategy_identity="source:owner",
        runtime_pin="sha256:" + "c" * 64,
        mount_id="example",
        temporary_bots=True,
        pr_delivery=False,
    )


@pytest.fixture
def control():
    store = Mock(spec_set=ReleaseStore)
    store.root = "test/"
    store.read.return_value = None
    store.resolve.return_value = None
    runtime = Mock(spec_set=MountRuntime)
    runtime.registry = store
    service = Service(
        cfg=policy(),
        environment="local",
        tenant="example",
        runtime=Mock(return_value=runtime),
        journal=Mock(),
        bots=Mock(),
        cache=Mock(),
    )
    assert isinstance(service, RsiControl)
    return service, runtime


@pytest.mark.parametrize(
    "actor",
    [Actor("other", "owner"), Actor("example", "reader"), Actor("example", "unknown")],
)
def test_deny_before_opening_runtime(control, actor):
    service, _ = control
    with pytest.raises(Rejected) as exc:
        service.execute_mounted_request(actor, "publish", {}, {}, {}, {}, "key", "")
    assert exc.value.failure is Failure.DENIED
    service.runtime.assert_not_called()
    service.journal.assert_not_called()


def test_staged_release_must_match_requested_identity(control):
    service, runtime = control
    runtime.stage.return_value = (
        Release("other@1.0.0", PROMPT, "sha256:" + "a" * 64),
        {},
    )
    body = {"name": "example", "version": "1.0.0", "type": "bundle", "protocol": PROMPT}
    with pytest.raises(Rejected) as exc:
        service.execute_mounted_request(
            OWNER, "publish", {}, {}, body, {"bundle": ("x.zip", b"data")}, "key", ""
        )
    assert exc.value.code == "manifest_mismatch"
    runtime.registry.activate.assert_not_called()
    runtime.registry.create.assert_not_called()
    runtime.registry.replace.assert_not_called()
    service.cache.return_value.release_lock.assert_called_once()


@pytest.mark.parametrize(("profile", "limit"), [(FULL, 86400), (SMOKE, 7200)])
def test_profile_budget_is_enforced_before_submission(profile, limit):
    assert (
        evaluation({"profile_ref": profile}, "repo", policy())["eval_timeout_s"]
        == limit
    )
    with pytest.raises(Rejected) as exc:
        evaluation({"profile_ref": profile, "timeout_s": limit + 1}, "repo", policy())
    assert exc.value.failure is Failure.INVALID
    assert exc.value.code == "invalid_timeout"


def test_evaluation_profile_can_set_a_default_below_its_maximum():
    cfg = policy()
    cfg.profiles[SMOKE]["max_timeout_s"] = 10800
    request = {"profile_ref": SMOKE}
    assert evaluation(request, "repo", cfg)["eval_timeout_s"] == 7200
    for seconds in (60, 10800):
        configured = request | {"timeout_s": seconds}
        assert evaluation(configured, "repo", cfg)["eval_timeout_s"] == seconds
    for seconds in (59, 10801, True, "7200", 7200.0):
        with pytest.raises(Rejected, match="invalid_timeout"):
            evaluation(request | {"timeout_s": seconds}, "repo", cfg)


def test_release_and_frozen_candidate_on_filesystem(control, tmp_path):
    """A mounted client can submit and fork locally without a platform client."""
    from agentclaw.community.core.evolution_runs.control.registry import MountedRegistry
    from agentclaw.community.core.evolution_runs.control.submissions import candidate_id
    from agentclaw.community.core.evolution_runs.mount_loop import MountRunSubmission
    from agentclaw.community.plugins.community.object_storage import (
        CommunityFsObjectStorage,
    )

    service, runtime = control
    registry = MountedRegistry(
        CommunityFsObjectStorage(str(tmp_path)), "local", frozenset({PROMPT})
    )
    runtime.registry = registry
    runtime.pin.side_effect = lambda pin: pin
    registry.create(
        "rsi/shared/repos/latest.json", b'{"demo":{"sha":"' + b"1" * 40 + b'"}}'
    )
    digest = "sha256:" + "b" * 64
    release = Release("demo/changes@1.0.0", PROMPT, digest)
    runtime.stage.return_value = (registry.record(release, activate=False), {})

    def payload(strategy_identity, release_protocol, **kwargs):
        return MountRunSubmission(**kwargs).to_payload_spec() | {
            "strategy_identity": strategy_identity,
            "release_protocol": release_protocol,
        }

    runtime.payload.side_effect = payload
    journal = service.journal.return_value
    journal.replay.return_value = None
    journal.submit.side_effect = ["first", "second"]

    def request(operation, key, body, files=None, ids=None):
        return service.execute_mounted_request(
            OWNER, operation, ids or {}, {}, body, files or {}, key, ""
        )

    description = {
        "name": "demo/changes",
        "version": "1.0.0",
        "protocol": PROMPT,
        "type": "bundle",
    }
    published = request(
        "publish", "publish", description, {"bundle": ("demo.zip", b"bundle")}
    )
    assert registry.resolve(release.ref) == release
    assert (
        request("publish", "publish", description, {"bundle": ("demo.zip", b"bundle")})
        == published
    )
    runtime.stage.assert_called_once()
    snapshot = request(
        "upload", "input", {"name": "data"}, {"file": ("note.md", b"sample")}
    )
    request_body = {
        "strategy_ref": release.ref,
        "execution_mode": "strategy_only",
        "target": {
            "kind": "repo",
            "repos": [{"name": "demo", "ref": "main", "allowlist": ["docs/**"]}],
        },
        "inputs": [{"alias": "notes", "input_id": snapshot["input_id"]}],
    }
    assert request("run_create", "start", request_body)["run_id"] == "first"
    first = journal.submit.call_args.args[3]
    assert first["spec"]["api"]["manifest"][0]["path"] == "inputs/notes/note.md"
    assert first["spec"]["plugin_sha256"] == digest
    assert first["spec"]["eval_timeout_s"] == 0
    first.update(
        repo_patches=[{"repo": "demo", "unified_diff": "sample"}],
        mount_state={"frozen_repos": {"demo": {"sha": "1" * 40}}},
    )
    parent = {"id": "first", "state": "completed", "payload": first}
    journal.get.return_value = parent
    body = {"candidate_id": candidate_id(parent), "profile_ref": FULL}
    result = request("append", "evaluate", body, ids={"rid": "first"})
    assert result["evaluation_id"] == "second"
    child = journal.submit.call_args.args[3]
    assert child["source_frozen"] == first["mount_state"]["frozen_repos"]
    assert child["repo_patches"] == first["repo_patches"]
    assert child["spec"]["api"]["parent_run_id"] == "first"
    assert child["spec"]["api"]["release_id"] == published["release_id"]
    assert "evaluation" not in first["spec"]["api"]["request"]
    runtime.payload.assert_called_once()


def test_bot_lease_survives_a_failed_delete(tmp_path):
    from agentclaw.community.core.evolution_runs.control.strategy_bots import (
        StrategyBotLease,
    )
    from agentclaw.community.plugins.community.object_storage import (
        CommunityFsObjectStorage,
    )

    storage = CommunityFsObjectStorage(str(tmp_path))
    platform, bots, jobs, journal = Mock(), Mock(), Mock(), Mock()
    bots.get_by_id_and_owner.return_value = {"entity_id": "owner", "owner_id": "owner"}
    bots.get_by_id_and_entity.return_value = None
    bots.is_soft_deleted.return_value = False
    jobs.find_job.return_value = None
    platform.create_bot.return_value = "child"
    platform.delete_bot.side_effect = [False, True]
    lease = StrategyBotLease(
        source="source:owner",
        namespace="sample",
        platform=Mock(get=lambda: platform),
        bots=Mock(get=lambda: bots),
        manifests=Mock(get=lambda: jobs),
        storage=Mock(get=lambda: storage),
        spawn_identity=lambda key: ("stable", "child"),
        repo_scope="repo",
        bot_scope="bot",
        instructions=lambda scope: "",
    )
    row = {
        "scope": "repo",
        "id": "job",
        "state": "running",
        "payload": {
            "operator": "owner",
            "spec": {
                "operator": "owner",
                "scope": "repo",
                "strategy_identity": "source:owner",
            },
            "mount_state": {"phase": "strategy_running", "deadline_ts": 10**12},
        },
    }
    assert lease.acquire(row) is None
    platform.create_bot.assert_called_once()
    journal.get.return_value = row
    bots.get_by_id_and_entity.return_value = {
        "bot_id": "child",
        "identity_bot_id": "source",
        "entity_id": "owner",
        "owner_id": "owner",
        "bot_type": "personal",
    }
    lease.reap("repo", journal)
    platform.delete_bot.assert_not_called()
    row["state"] = "cancelled"
    lease.reap("repo", journal)
    assert storage.list_objects("rsi/strategy-bots/")
    lease.reap("repo", journal)
    assert not storage.list_objects("rsi/strategy-bots/")
    assert platform.delete_bot.call_count == 2
    platform.delete_bot.assert_called_with("child", owner_id="owner")


def test_snapshot_recovery_never_rebinds_a_published_request():
    import json
    from types import SimpleNamespace

    from agentclaw.community.core.evolution_runs.control.snapshots import resolve_job

    blobs = {}
    store = SimpleNamespace(read_bytes=blobs.get, write_bytes=blobs.__setitem__)
    spec = SimpleNamespace(run_id="run")
    source = {"repository": "demo", "repositories": ["demo"], "ref": "main"}
    api = {"environment": "test", "snapshot_request": source}
    assert resolve_job(store, spec, api, 100, 1) == (None, 100)
    assert resolve_job(store, spec, api, 120, 50) == (None, 100)
    with pytest.raises(Rejected, match="snapshot_timeout"):
        resolve_job(store, spec, api, 120, 101)
    with pytest.raises(Rejected, match="snapshot_request_mismatch"):
        resolve_job(
            store, spec, api | {"snapshot_request": source | {"ref": "other"}}, 120, 50
        )
    key, raw = next(iter(blobs.items()))
    blobs[key.replace("/requests/", "/results/")] = json.dumps(
        {"request": json.loads(raw), "status": "ready", "pins": {"demo": "a" * 40}}
    ).encode()
    assert resolve_job(store, spec, api, 120, 50) == (["demo=" + "a" * 40], 100)


def test_legacy_policy_preserves_old_constructor_slots():
    from dataclasses import replace

    original = policy()
    args = list(vars(original).values())[:20]
    legacy = MountedPolicy(
        *args, "main", ("demo",), 600, 7200, frozenset({"judge"}), frozenset({"old"})
    )
    assert legacy.snapshot_ref == "main"
    assert legacy.bot_judge_models == {"judge"}
    assert legacy.bot_review_conditions == {"old"}
    assert not legacy.dataset_sources and not legacy.target_sources
    assert (
        replace(original, bot_review_conditions=frozenset({"old"})).approval_profiles
        == original.approval_profiles
    )


def test_runtime_pin_supports_legacy_adapters_and_respects_resolver_failures():
    from agentclaw.community.core.evolution_runs.control.submissions import runtime_pin

    class Explicit(MountRuntime):
        def pin(self, value):
            return "legacy-" + value

    class Duck:
        def pin(self, value):
            return "duck-" + value

    class Current(Duck):
        def runtime_digest(self, fallback):
            if fallback == "error":
                raise RuntimeError("unavailable")
            return fallback

    assert runtime_pin(Explicit(), "pin") == "legacy-pin"
    assert runtime_pin(Duck(), "pin") == "duck-pin"
    assert runtime_pin(Current(), "chosen") == "chosen"
    assert not runtime_pin(Current(), "")
    with pytest.raises(RuntimeError, match="unavailable"):
        runtime_pin(Current(), "error")
