"""Live admission and immutable, private Bot loop evidence."""

import json
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agentclaw.community.core.evolution_runs.control import bot_access
from agentclaw.community.core.evolution_runs.control.experience_dataset import (
    stage_experience,
)
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
    DefaultBotExperienceExporter,
)
from .test_mounted_http import api as api


class Store(dict):
    def read_bytes(self, key):
        return self.get(key)

    def create_once(self, key, data):
        self.setdefault(key, data)


def selection(**options):
    return BotExperienceSnapshotSpec(
        bot_id="target",
        owner_id="user",
        entity_id="entity",
        actor_id="user",
        draft_only=True,
        revision_ref="revision",
        include_genome=False,
        days=7,
        limit=10,
        **options,
    )


def stage(store, exporter, folder, index=1, **options):
    spec = NS(bot_experience=selection(**options), run_id=f"round{index}")
    api = dict(owner="user", tenant="tenant", environment="local", experience_version=1)
    payload = dict(spec={"api": api}, round_index=index, loop_root_run_id="round1")
    stage_experience(store, exporter, spec, payload, folder)


@pytest.mark.parametrize(
    "sessions,feedback", [(True, True), (False, True), (True, False)]
)
def test_three_rounds_freeze_selected_sources(tmp_path, sessions, feedback):
    chats = Mock()
    chats.list_ocb_traces.return_value = (
        [
            dict(
                id="private",
                bot_id="target",
                user_id="secret",
                session_key="secret",
                metadata={"cookie": "secret"},
                input="help person@example.org",
                output_preview="token=secret",
            )
        ],
        1,
    )
    loader = Mock(
        return_value=[
            dict(
                id="1",
                feedback_type="like",
                comment="call 13812345678",
                private="secret",
            )
        ]
    )
    exporter = DefaultBotExperienceExporter(chat_repo=chats, feedback_loader=loader)
    store = Store()
    for i in (1, 2, 3):
        folder = tmp_path / str(i)
        stage(
            store,
            exporter,
            folder,
            i,
            include_sessions=sessions,
            include_feedback=feedback,
        )
        manifest = json.loads((folder / "experience/manifest.json").read_bytes())
        assert manifest["root_run_id"] == "round1"
        for name, enabled in (("sessions", sessions), ("feedback", feedback)):
            path = folder / "experience" / (name + ".jsonl")
            assert path.exists() == enabled
            if enabled:
                assert manifest["counts"][name] == 1
                assert (
                    path.read_bytes()
                    == (tmp_path / "1" / "experience" / path.name).read_bytes()
                )
                assert "[redacted]" in path.read_text()
    assert chats.list_ocb_traces.call_count == int(sessions)
    assert loader.call_count == int(feedback)
    chats.list_ocb_observations.assert_not_called()
    assert len(store) == 2
    assert (
        store[next(k for k in store if k.endswith(".manifest"))]
        == (tmp_path / "1" / "experience" / "manifest.json").read_bytes()
    )
    for private in (b"secret", b"person@example", b"13812345678", b"private"):
        assert private not in next(iter(store.values()))


def test_lost_rebound_or_corrupted_snapshot_cannot_recapture(tmp_path):
    store = Store()
    chats = Mock()
    chats.list_ocb_traces.return_value = ([], 0)
    chats.list_traces.return_value = ([], 0)
    exporter = DefaultBotExperienceExporter(
        chat_repo=chats, feedback_loader=lambda _: []
    )
    stage(store, exporter, tmp_path / "first")
    with pytest.raises(Rejected):
        stage(store, exporter, tmp_path / "foreign", 2, include_feedback=False)
    key = next(iter(store))
    data = json.loads(store[key])
    data["files"]["feedback"] = "forged"
    store[key] = json.dumps(data).encode()
    with pytest.raises(Rejected):
        stage(store, exporter, tmp_path / "bad", 2)
    with pytest.raises(Rejected):
        stage(Store(), exporter, tmp_path / "missing", 3)
    assert chats.list_ocb_traces.call_count == 1


def test_live_resolution_checks_ownership_and_excludes_executors(monkeypatch):
    resolver = Mock()
    resolver.return_value.resolve.return_value = NS(
        entity_id="entity",
        current_owner_id="user",
        bot_id="target",
        bot={"bot_type": "service", "engine_type": "openclaw"},
    )
    monkeypatch.setattr(bot_access, "BotAddressResolver", resolver)
    permission = Mock(return_value=bot_access.PermissionLevel.ADMIN)
    monkeypatch.setattr(bot_access, "resolve_explicit_permission_level", permission)
    opts = dict(
        tenant="t",
        bots=Mock(),
        collaborators=Mock(),
        targets={},
        executor="source:user",
        dynamic=True,
        sources={},
    )
    s = selection()
    assert bot_access.resolve_service_bot(s, **opts).owner_id == "user"
    for blocked in [
        dict(dynamic=False),
        dict(sources={"entity": "target:entity"}),
        dict(targets={"target:entity": "other"}),
    ]:
        with pytest.raises(PermissionError):
            bot_access.resolve_service_bot(s, **(opts | blocked))
    for changed in [
        dict(owner_id="other"),
        dict(entity_id="other"),
        dict(actor_id="other"),
    ]:
        with pytest.raises(PermissionError):
            bot_access.resolve_service_bot(replace(s, **changed), **opts)
    bot = resolver.return_value.resolve.return_value.bot
    bot["ext"] = {"owner_handoff": {"operation": "pending"}}
    with pytest.raises(PermissionError, match="handoff"):
        bot_access.resolve_service_bot(s, **opts)
    bot.pop("ext")
    bot["active_engine"] = "other"
    with pytest.raises(PermissionError, match="OpenClaw"):
        bot_access.resolve_service_bot(s, **opts)
    bot.pop("active_engine")
    permission.return_value = 0
    with pytest.raises(PermissionError):
        bot_access.resolve_service_bot(s, **opts)


def published_profile(api):
    call = api.request
    call(
        "POST",
        "/bot/benchmarks",
        201,
        json=dict(
            name="tasks",
            version="1",
            cases=[dict(case_id="one", turns=["hi"], keywords=["yes"])],
        ),
    )
    call(
        "POST",
        "/bot/evaluators",
        201,
        json=dict(name="judge", version="1", rule={"kind": "keywords"}),
    )
    path = "/bot/evaluation-profiles"
    config = dict(
        profile_ref="bot-registered@1.0.0",
        benchmark_ref="tasks@1",
        evaluator_ref="judge@1",
    )
    p = call("POST", path, 201, json={"evaluation": config})
    ref = p["profile_id"]

    def change(p, status):
        return call(
            "POST",
            path + "/" + ref + ":transition",
            json=dict(status=status, reason="test"),
            headers={"If-Match": p["etag"]},
        )

    return change(change(p, "active"), "approved"), change


def test_dynamic_user_and_only_explicitly_shared_profile(api):
    p, change = published_profile(api)
    path = "/bot/evaluation-profiles"
    ref = p["profile_id"]
    call = api.request
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        bot_strategy_sources={"other": "private:other"},
    )
    api.caller.user_id = "other"
    api.bots.resolve.return_value.owner_id = "other"
    body = dict(
        strategy_ref="examples/goal@1.0.0",
        execution_mode="strategy_and_eval",
        target=dict(kind="bot", bot_id="second:other"),
        params=dict(goal="improve", include_feedback=True, include_sessions=True),
        evaluation={"profile_ref": ref},
    )
    call("POST", "/runs", 404, json=body)
    api.service.cfg = replace(api.service.cfg, shared_bot_profiles={ref: "user"})
    assert call("GET", path)["items"][0]["profile_id"] == ref
    assert call("GET", path + "/" + ref)["status"] == "approved"
    rid = call("POST", "/runs", 202, json=body)["run_id"]
    spec = api.journal[rid]["payload"]["spec"]
    assert spec["api"]["owner"] == "other"
    assert spec["api"]["profile_publisher"] == "user"
    assert spec["strategy_identity"] == "private:other"
    assert spec["api"]["experience_version"] == 1
    assert (
        call("GET", "/runs/" + rid + "/strategy-input")["experience"]["status"]
        == "pending"
    )
    call(
        "POST",
        "/runs",
        403,
        json=body | {"target": dict(kind="bot", bot_id="private:other")},
    )
    assert call("GET", "/runs/" + rid)["evaluation_profile_status"] == "approved"
    assert call("GET", "/bot/benchmarks")["total"] == 0
    api.caller.user_id = "user"
    call("GET", "/runs/" + rid, 404)
    change(p, "disabled")
    api.caller.user_id = "other"
    call("POST", "/runs", 409, json=body)


def test_leases_pin_the_correct_operator_source():
    from agentclaw.community.core.evolution_runs.control.strategy_bots import (
        StrategyBotLease,
        StrategyBotError,
    )

    lease = StrategyBotLease(
        source="default:user",
        bot_sources={"other": "private:other"},
        namespace="local/test",
        platform=Mock(),
        bots=Mock(),
        manifests=Mock(),
        storage=Mock(),
        spawn_identity=lambda k: (k, "child"),
        repo_scope="repo",
        bot_scope="bot",
        instructions=lambda _: "",
    )
    spec = {
        "scope": "bot",
        "operator": "other",
        "strategy_identity": "private:other",
        "bot_experience": {"bot_id": "target", "actor_id": "other"},
    }
    row = {"id": "run", "scope": "bot", "payload": {"operator": "other", "spec": spec}}
    assert lease._identity(row)[:2] == ("other", "private")
    assert lease.source_for(spec | {"scope": "repo"}) == "default:user"
    spec["strategy_identity"] = "default:user"
    with pytest.raises(StrategyBotError):
        lease._identity(row)


def test_unselected_sources_and_foreign_traces(tmp_path):
    chats, feedback = Mock(), Mock()
    exporter = DefaultBotExperienceExporter(chat_repo=chats, feedback_loader=feedback)
    exporter.export_to_input_dir(
        selection(include_sessions=False, include_feedback=False), tmp_path
    )
    assert not (tmp_path / "experience").exists()
    chats.list_ocb_traces.assert_not_called()
    feedback.assert_not_called()
    chats.list_ocb_traces.return_value = (
        [{"bot_id": "another", "input": "private"}],
        1,
    )
    with pytest.raises(PermissionError):
        exporter.export_to_input_dir(selection(include_feedback=False), tmp_path)
    assert not (tmp_path / "experience").exists()


def test_new_owner_needs_only_target_and_cannot_escalate(api):
    from agentclaw.community.core.evolution_runs.control.strategy_bots import (
        StrategyBotLease,
        StrategyBotError,
    )

    profile, change = published_profile(api)
    pid = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={pid: "user"},
        self_service_bot_profile=pid,
        strategy_identity="",
        bot_targets={},
    )
    api.caller.user_id = "newcomer"
    api.bots.resolve.return_value.owner_id = "newcomer"
    call = api.request
    body = {"target": {"kind": "bot", "bot_id": "mine"}}
    rid = call("POST", "/runs", 202, json=body, key="start")["run_id"]
    row = api.journal[rid]
    spec = row["payload"]["spec"]
    assert spec["strategy_identity"] == "mine:newcomer"
    assert spec["api"]["owner_source"] and spec["api"]["owner_profile"] == pid
    assert spec["api"]["profile_publisher"] == "user"
    assert (
        not spec["bot_experience"]["include_sessions"]
        and not spec["bot_experience"]["include_feedback"]
    )
    assert spec["bot_experience"]["allowed_genes"] == ["persona/AGENTS.md"]
    assert call("GET", "/runs/" + rid)["evaluation_profile_status"] == "approved"
    assert call("GET", "/runs")["total"] == 1
    assert call("POST", "/runs", 202, json=body, key="start")["run_id"] == rid
    assert call("POST", "/runs/" + rid + ":clone", 202, json={})["run_id"] != rid
    call("GET", "/datasets", 403)
    call("POST", "/strategies", 403, json={})
    call("POST", "/bot/evaluation-profiles", 403, json={"evaluation_id": rid})
    call("POST", "/runs", 403, json={"target": {"kind": "repo"}})
    call("POST", "/runs", 403, json=body | {"strategy_ref": "other/strategy@1"})
    call(
        "POST",
        "/runs",
        403,
        json=body | {"evaluation": {"profile_ref": "bot-keywords@1.0.0"}},
    )
    call(
        "POST", "/runs", 403, json={"target": {"kind": "bot", "bot_id": "mine:foreign"}}
    )
    call("POST", "/runs/" + rid + ":clone", 403, json={"target": {"kind": "repo"}})
    api.bots.resolve.return_value.owner_id = "foreign"
    call("POST", "/runs", 403, json=body)
    api.bots.resolve.return_value.owner_id = "newcomer"
    api.caller.user_id = "someone"
    call("GET", "/runs/" + rid, 404)
    api.caller.user_id = "newcomer"
    repo = Mock()
    repo.get.return_value.get_by_id_and_owner.return_value = {
        "owner_id": "newcomer",
        "entity_id": "newcomer",
        "bot_type": "service",
        "bot_id": "mine",
    }
    repo.get.return_value.get_by_id_and_entity.return_value = None
    repo.get.return_value.is_soft_deleted.return_value = False
    platform = Mock()
    platform.get.return_value.create_bot.return_value = "child"
    manifests = Mock()
    manifests.get.return_value.find_job.return_value = None
    storage = Mock()
    storage.get.return_value = api.storage
    lease = StrategyBotLease(
        source="",
        namespace="local/test",
        platform=platform,
        bots=repo,
        manifests=manifests,
        storage=storage,
        spawn_identity=lambda k: (k, "child"),
        repo_scope="repo",
        bot_scope=row["scope"],
        instructions=lambda _: "",
    )
    assert lease.acquire(row) is None
    args = platform.get.return_value.create_bot.call_args.kwargs
    assert args["owner_id"] == "newcomer" and args["spec"].identity_bot_id == "mine"
    assert args["spec"].bot_type == "personal"
    spec["strategy_identity"] = "foreign:newcomer"
    with pytest.raises(StrategyBotError):
        lease.acquire(row)
    spec["strategy_identity"] = "mine:newcomer"
    repo.get.return_value.get_by_id_and_owner.return_value["owner_id"] = "foreign"
    with pytest.raises(StrategyBotError):
        lease.acquire(row)
    platform.get.return_value.create_bot.assert_called_once()
    api.caller.user_id = "user"
    change(profile, "disabled")
    api.caller.user_id = "newcomer"
    call("POST", "/runs", 409, json=body)


def test_owner_retry_keeps_experience_and_clone_starts_fresh(api, tmp_path):
    from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
    from agentclaw.community.core.evolution_runs.mount_loop import _spec_from_payload

    profile, _ = published_profile(api)
    ref = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={ref: "user"},
        self_service_bot_profile=ref,
    )
    api.caller.user_id = api.bots.resolve.return_value.owner_id = "newcomer"
    call = api.request
    body = {
        "target": {"kind": "bot", "bot_id": "mine"},
        "params": {"include_feedback": True},
    }
    rid = call("POST", "/runs", 202, json=body)["run_id"]
    store = Store()
    loader = Mock(return_value=[{"comment": "original"}])
    driver = ApiMountDriver(
        coordinator=Mock(),
        journal=api.journal,
        store=store,
        sandbox=Mock(),
        experience_exporter=DefaultBotExperienceExporter(feedback_loader=loader),
    )

    def capture(run_id):
        row = api.journal[run_id]
        row["state"] = "running"
        spec = _spec_from_payload(run_id, row["payload"]["spec"])
        driver._export_experience(spec, tmp_path / run_id)
        api.storage.update(store)
        row["state"] = "failed"
        return call("GET", f"/runs/{run_id}/strategy-input")["experience"]

    original = capture(rid)
    loader.return_value = [{"comment": "new"}]
    from copy import deepcopy

    successor = deepcopy(api.journal[rid])
    successor["id"] = "successor"
    successor["payload"].update(loop_root_run_id=rid, round_index=2)
    api.journal["successor"] = successor
    retry = call("POST", "/runs/successor:retry", 202, json={})["run_id"]
    assert capture(retry) == original
    assert loader.call_count == 1
    retry_again = call("POST", f"/runs/{retry}:retry", 202, json={})["run_id"]
    assert capture(retry_again) == original
    assert loader.call_count == 1
    clone = call("POST", f"/runs/{rid}:clone", 202, json={})["run_id"]
    assert capture(clone)["sha256"] != original["sha256"]
    assert loader.call_count == 2


def test_shared_profile_survives_clone_and_both_evaluation_retries(api):
    profile, _ = published_profile(api)
    ref = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={ref: "user"},
        bot_strategy_sources={"other": "private:other"},
    )
    api.caller.user_id = api.bots.resolve.return_value.owner_id = "other"
    call = api.request
    body = dict(
        strategy_ref="examples/goal@1.0.0",
        execution_mode="strategy_and_eval",
        target=dict(kind="bot", bot_id="second:other"),
        params=dict(goal="improve"),
        evaluation={"profile_ref": ref, "timeout_s": 1200},
    )
    rid = call("POST", "/runs", 202, json=body)["run_id"]
    row = api.journal[rid]
    row["state"] = "failed"
    row["payload"].update(
        mount_state={"phase": "failed"}, candidate={"patch_sha256": "fixed"}
    )
    clone = call("POST", f"/runs/{rid}:clone", 202, json={})["run_id"]
    retry = call("POST", f"/evaluations/{rid}:retry", 202)["evaluation_id"]
    api.journal[retry]["state"] = "failed"
    again = call("POST", f"/evaluations/{retry}:retry", 202)["evaluation_id"]
    for item in (rid, clone, retry, again):
        spec = api.journal[item]["payload"]["spec"]
        assert spec["api"]["profile_publisher"] == "user"
        assert spec["api"]["shared_profile_ref"] == ref
        assert "bp_" + spec["conditions_sha256"] == ref
        assert spec["eval_timeout_s"] == 1200
    api.service.cfg = replace(api.service.cfg, shared_bot_profiles={})
    call("POST", f"/evaluations/{rid}:retry", 409)
    call("POST", f"/runs/{rid}:clone", 409, json={})


def test_owner_clones_successor_without_inheriting_server_feedback(api):
    profile, _ = published_profile(api)
    ref = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={ref: "user"},
        self_service_bot_profile=ref,
    )
    api.caller.user_id = api.bots.resolve.return_value.owner_id = "newcomer"
    call = api.request
    body = {"target": {"kind": "bot", "bot_id": "mine"}}
    rid = call("POST", "/runs", 202, json=body)["run_id"]
    p = api.journal[rid]["payload"]
    p.update(round_index=2, loop_root_run_id="first")
    original = p["spec"]["api"]
    original["request"]["feedback"] = {"evaluation_id": "first"}
    original.update(inherit_candidate=True, feedback={"evaluation_id": "first"})
    clone = call("POST", f"/runs/{rid}:clone", 202, json={})["run_id"]
    copied = api.journal[clone]["payload"]["spec"]["api"]
    assert "feedback" not in copied["request"] and "feedback" not in copied
    assert copied["profile_publisher"] == "user"
    assert "feedback" in original["request"]
    call(
        "POST", f"/runs/{rid}:clone", 422, json={"feedback": {"evaluation_id": "other"}}
    )


def test_capture_requires_atomic_storage_and_uses_the_winning_write(tmp_path):
    first = Store()
    exporter = DefaultBotExperienceExporter(
        feedback_loader=lambda _: [{"comment": "winner"}]
    )
    stage(first, exporter, tmp_path / "first", include_sessions=False)
    unsupported = NS(read_bytes=lambda _: None, write_bytes=Mock())
    loader = Mock(return_value=[{"comment": "loser"}])
    other = DefaultBotExperienceExporter(feedback_loader=loader)
    with pytest.raises(Rejected, match="immutable_storage_required"):
        stage(unsupported, other, tmp_path / "unsupported", include_sessions=False)
    loader.assert_not_called()
    unsupported.write_bytes.assert_not_called()

    class RacingStore(Store):
        def create_once(self, key, data):
            self.setdefault(key, first[key])
            super().create_once(key, data)

    race = RacingStore()
    stage(race, other, tmp_path / "other", include_sessions=False)
    assert race == first
    feedback = tmp_path / "other/experience/feedback.jsonl"
    assert json.loads(feedback.read_text())["comment"] == "winner"


def test_cancel_before_capture_then_start_and_advance_round(api):
    from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
    from agentclaw.community.core.evolution_runs.control.rounds import finish_round
    from agentclaw.community.core.evolution_runs.mount_loop import _spec_from_payload

    profile, _ = published_profile(api)
    ref = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={ref: "user"},
        self_service_bot_profile=ref,
    )
    api.caller.user_id = api.bots.resolve.return_value.owner_id = "newcomer"
    call = api.request
    body = {
        "target": {"kind": "bot", "bot_id": "mine"},
        "params": {"include_feedback": True},
    }
    rid = call("POST", "/runs", 202, json=body)["run_id"]
    call("POST", f"/runs/{rid}:cancel", 202)
    retry = call("POST", f"/runs/{rid}:retry", 202)["run_id"]
    row = api.journal[retry]
    row["state"] = "running"
    payload = row["payload"]
    assert "experience_root" not in payload["spec"]["api"]
    registry = api.service.runtime().registry
    loader = Mock(return_value=[{"comment": "initial"}])
    uploaded = []
    bridge = NS(
        read_bytes=api.storage.get,
        write_bytes=api.storage.__setitem__,
        upload_dir=lambda folder, key: uploaded.append(
            (folder / "experience/feedback.jsonl").read_bytes()
        ),
    )
    sandbox = Mock()
    sandbox.start.return_value = {
        "sandbox": "isolated",
        "ownership": {"rsi_run": retry},
    }
    driver = ApiMountDriver(
        journal=api.journal,
        coordinator=Mock(),
        store=bridge,
        snapshot_store=registry,
        sandbox=sandbox,
        experience_exporter=DefaultBotExperienceExporter(feedback_loader=loader),
    )
    state = driver.start_strategy(_spec_from_payload(retry, payload["spec"]))
    assert (
        state.phase == "strategy_running"
        and json.loads(uploaded[0])["comment"] == "initial"
    )
    assert (
        call("GET", f"/runs/{retry}/strategy-input")["experience"]["root_run_id"]
        == retry
    )
    key = next(
        k for k in api.storage if k.endswith("/bot-experience/" + retry + ".json")
    )
    captured = api.storage[key]
    registry.create_once(key, b"competitor")
    assert registry.read_bytes(key) == captured

    # Exercise the scheduler's actual successor fields and the HTTP retry boundary.
    payload["spec"]["max_rounds"] = 2
    payload.update(
        gate={"verdict": "FAIL"},
        bot_eval_pair={"candidate": {"cases": [{"passed": False}]}},
        feedback={"evaluation_id": retry, "sha256": "digest"},
    )

    def enqueue(parent, finished, child, seconds):
        api.journal.move(parent, "completed", finished)
        return api.journal.submit(parent["scope"], "next", "next", child, seconds)

    api.journal.complete_and_enqueue = enqueue
    next_id = finish_round(api.journal, row, payload)
    child = api.journal[next_id]
    assert child["payload"]["round_index"] == 2
    child["state"] = "failed"
    again = call("POST", f"/runs/{next_id}:retry", 202)["run_id"]
    assert api.journal[again]["payload"]["spec"]["api"]["experience_root"] == retry
    del api.storage[key]
    call("POST", f"/runs/{next_id}:retry", 409)
    api.journal[again]["state"] = "failed"
    call("POST", f"/runs/{again}:retry", 409)
    loader.assert_called_once()


def test_static_operator_history_remains_usable_on_legacy_bridge(api, tmp_path):
    from agentclaw.community.core.evolution_runs.control.driver import ApiMountDriver
    from agentclaw.community.core.evolution_runs.mount_loop import _spec_from_payload

    body = dict(
        strategy_ref="examples/goal@1.0.0",
        execution_mode="strategy_only",
        target={"kind": "bot", "bot_id": "target"},
        params={"goal": "improve", "include_feedback": True},
    )
    rid = api.request("POST", "/runs", 202, json=body)["run_id"]
    row = api.journal[rid]
    row["state"] = "running"
    spec = _spec_from_payload(rid, row["payload"]["spec"])
    driver = ApiMountDriver(
        journal=api.journal,
        coordinator=Mock(),
        sandbox=Mock(),
        store=NS(read_bytes=api.storage.get),
        experience_exporter=DefaultBotExperienceExporter(
            feedback_loader=lambda _: [{"comment": "original"}]
        ),
    )
    driver._export_experience(spec, tmp_path)
    assert "original" in (tmp_path / "experience/feedback.jsonl").read_text()
    from copy import deepcopy

    successor = deepcopy(row)
    successor["id"] = "later"
    successor["payload"].update(loop_root_run_id=rid, round_index=2)
    api.journal["later"] = successor
    later = _spec_from_payload("later", successor["payload"]["spec"])
    driver._export_experience(later, tmp_path / "before")
    successor["state"] = "failed"
    retry = api.request("POST", "/runs/later:retry", 202)["run_id"]
    retried = api.journal[retry]
    retried["state"] = "running"
    retry_spec = _spec_from_payload(retry, retried["payload"]["spec"])
    assert "experience_root" not in retried["payload"]["spec"]["api"]
    driver._export_experience(retry_spec, tmp_path / "retry-old")

    upgraded = ApiMountDriver(
        journal=api.journal,
        coordinator=Mock(),
        sandbox=Mock(),
        store=NS(read_bytes=api.storage.get),
        snapshot_store=api.service.runtime().registry,
        experience_exporter=DefaultBotExperienceExporter(
            feedback_loader=lambda _: [{"comment": "new export"}]
        ),
    )
    successor["state"] = "running"
    upgraded._export_experience(later, tmp_path / "after")
    upgraded._export_experience(retry_spec, tmp_path / "retry-new")
    for path in ("after", "retry-new"):
        folder = tmp_path / path / "experience"
        assert "new export" in (folder / "feedback.jsonl").read_text()
        assert not (folder / "manifest.json").exists()

    key = (
        api.service.runtime().registry.root
        + f"control/{api.caller.tenant}/user/bot-experience/{rid}.json"
    )
    api.storage[key + ".manifest"] = b"{}"
    successor["state"] = "failed"
    api.request("POST", "/runs/later:retry", 409)
    successor["state"] = "running"
    with pytest.raises(Rejected, match="missing_experience_snapshot"):
        upgraded._export_experience(later, tmp_path / "lost")
    row["payload"]["spec"]["api"]["experience_root"] = "pinned"
    with pytest.raises(Rejected, match="immutable_storage_required"):
        driver._export_experience(spec, tmp_path / "blocked")


def test_owner_quota_replay_and_unavailable_target_isolation(api):
    profile, _ = published_profile(api)
    ref = profile["profile_id"]
    api.service.cfg = replace(
        api.policy,
        dynamic_bot_targets=True,
        shared_bot_profiles={ref: "user"},
        self_service_bot_profile=ref,
        self_service_max_active_runs=1,
    )
    api.caller.user_id = api.bots.resolve.return_value.owner_id = "newcomer"
    call = api.request
    body = {"target": {"kind": "bot", "bot_id": "mine"}}
    rid = call("POST", "/runs", 202, json=body, key="first")["run_id"]
    assert call("POST", "/runs", 202, json=body, key="first")["run_id"] == rid
    call("POST", "/runs", 409, json=body)
    call("POST", f"/runs/{rid}:clone", 409, json={})
    call("POST", f"/runs/{rid}:cancel", 202)
    active = call(
        "POST", "/runs", 202, json={"target": {"kind": "bot", "bot_id": "second"}}
    )["run_id"]
    call("POST", f"/runs/{rid}:retry", 409)

    def resolve(spec):
        if spec.bot_id == "mine":
            raise PermissionError("target is being transferred")
        return NS(owner_id="newcomer")

    api.bots.resolve.side_effect = resolve
    assert [r["run_id"] for r in call("GET", "/runs")["items"]] == [active]
    call("GET", f"/runs/{rid}", 403)
