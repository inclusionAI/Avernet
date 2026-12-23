"""Publication preflight exercises isolated, concurrent checks."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.service_bot.services import publish_precheck as precheck
from agentclaw.community.core.service_bot.services import publish_ignore_service as service
from agentclaw.community.kernel.publish_ignore import PublishIgnoreError
from agentclaw.community.kernel.file_count import FileCountPolicy


def count(n=50000, complete=True):
    return dict(status="success", file_count=n, skills_local_file_count=2, complete=complete)


def links(*paths):
    return dict(status="success", target_id="internal-id", conflicts=list(paths))


POLICY = FileCountPolicy(("workspace/ignored",), 3, "openclaw")


async def run(counts, targets):
    counts.prepare_draft.return_value = POLICY
    data = await precheck.run("bot", "entity", "actor", "rid", precheck.PublishPrecheckRequest(
        stage="verify"), counts, targets)
    for value in (data, *data["items"]):
        assert value["status"] == value["decision"] in {"STOP", "PASS", "WARN"}
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize("n,decision", [(6000, "PASS"), (6001, "WARN")])
async def test_threshold(n, decision):
    counts, targets = AsyncMock(), AsyncMock()
    counts.query.return_value = dict(results=[count(n)], ignore_revision=3)
    targets.draft_symlinks.return_value = dict(results=[links()])
    result = await run(counts, targets)
    assert counts.query.await_args.args[0].timeout_seconds == 10.0
    assert precheck.ITEM_SECONDS[precheck.COUNT] > 12
    assert result["items"][0]["decision"] == result["decision"] == decision
    assert result["items"][0]["solutions"][0]["requires_rebuild"] is False
    assert "phase" not in result and "version" not in result


@pytest.mark.asyncio
async def test_snapshot_failure_does_not_fall_back_to_empty_exclusions():
    counts, targets = AsyncMock(), AsyncMock()
    counts.prepare_draft.side_effect = RuntimeError("db")
    result = await run(counts, targets)
    assert result["decision"] == "WARN" and result["summary"]["failed"] == 2
    assert not counts.query.called


@pytest.mark.asyncio
async def test_parallel_and_grouped():
    counts, targets = AsyncMock(), AsyncMock()
    barrier = asyncio.Barrier(2)

    async def query(q, actor, *, is_admin, policy):
        assert policy is POLICY
        assert (q.stage, q.entity_id, q.path, q.count_mode, actor, is_admin) == (
            "draft", "entity", ".", "effective", "actor", False)
        await barrier.wait()
        return dict(results=[count()], ignore_revision=3)

    async def symlinks(q, policy, actor, *, progress):
        assert policy is POLICY
        assert (q.stage, q.entity_id, actor) == ("verify", "entity", "actor")
        await barrier.wait()
        return dict(results=[links("workspace/skills-pool", "foo"), links("foo")])

    counts.query.side_effect = query
    targets.draft_symlinks.side_effect = symlinks
    result = await asyncio.wait_for(run(counts, targets), 2)
    assert result["decision"] == "STOP"
    first, second = result["items"]
    counts.prepare_draft.assert_awaited_once()
    assert first["decision"] == "WARN"
    assert first["result"]["file_count"] == 50000
    assert second["result"]["conflicts"] == [
        {"path": "foo", "can_ignore": True}, {"path": "workspace/skills-pool", "can_ignore": False}]
    assert [s["type"] for s in second["solutions"]] == ["ADD_BUILD_IGNORE", "MANUAL_FIX"]
    assert "target_id" not in str(result) and "internal-id" not in str(result)
    assert "suggested_paths" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["item", "global"])
async def test_timeout_cancels_only_unfinished_check(monkeypatch, budget):
    if budget == "item":
        monkeypatch.setitem(precheck.ITEM_SECONDS, precheck.LINKS, 0.05)
    else:
        monkeypatch.setattr(precheck, "TOTAL_SECONDS", 0.05)
    counts, targets = AsyncMock(), AsyncMock()
    counts.query.return_value = dict(results=[count(8), count(8)], ignore_revision=2)
    cancelled = asyncio.Event()

    async def slow(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    targets.draft_symlinks.side_effect = slow
    data = await asyncio.wait_for(run(counts, targets), 1)
    assert data["decision"] == "WARN" and cancelled.is_set()
    assert data["items"][0]["result"]["file_count"] == 8
    assert data["items"][1]["execution_status"] == "TIMEOUT"


@pytest.mark.asyncio
async def test_incomplete_checks_retain_partial_data():
    counts, targets = AsyncMock(), AsyncMock()
    counts.query.return_value = dict(results=[count(6, False)], ignore_revision=2)
    targets.draft_symlinks.return_value = dict(results=[links("workspace"), dict(status="failed")])
    data = await run(counts, targets)
    c, t = data["items"]
    assert c["execution_status"] == t["execution_status"] == "PARTIAL"
    assert c["decision"] == "WARN" and not c["result"]["complete"]
    assert t["result"]["conflicts"] == [{"path": "workspace", "can_ignore": False}]
    assert (t["result"]["checked_instance_count"], t["result"]["instance_count"]) == (1, 2)
    assert data["decision"] == "STOP"
    assert data["summary"] == dict(total=2, warning=1, blocked=1, skipped=0, failed=2, passed=0)


@pytest.mark.asyncio
async def test_isolated_errors_and_skip():
    counts, targets = AsyncMock(), AsyncMock()
    counts.query.return_value = dict(results=[dict(status="timeout")])
    targets.draft_symlinks.side_effect = PublishIgnoreError("stage_not_bound")
    before = await run(counts, targets)
    assert before["items"][1]["status"] == "PASS"
    assert before["items"][1]["execution_status"] == "SKIPPED"
    assert before["summary"]["skipped"] == 1 and before["summary"]["passed"] == 0
    assert before["decision"] == "WARN" and before["items"][0]["execution_status"] == "TIMEOUT"
    counts.query.side_effect = RuntimeError("sensitive detail")
    targets.draft_symlinks.side_effect = PublishIgnoreError("artifact_unavailable")
    data = await run(counts, targets)
    assert "sensitive detail" not in str(data)
    assert data["items"][1]["reason_code"] == "artifact_unavailable"
    assert data["summary"]["failed"] == 2 and data["decision"] == "WARN"


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", ["item", "global", "cancel"])
async def test_mixed_target_timeout_preserves_completed_conflict(monkeypatch, tmp_path, budget):
    counts = AsyncMock()
    counts.query.return_value = dict(results=[count()], ignore_revision=1)
    bot = dict(id=1, entity_id="entity", bot_id="bot")
    runtime, publishes = AsyncMock(), Mock()
    targets = service.PublishIgnoreService(None, None, None, None, runtime, "test", publishes)
    targets._resolve_targets = AsyncMock(return_value=(None, ["fast", "slow"], bot))
    runtime.draft_paths.return_value = dict(paths=["workspace/conflict"], cli_paths=[])
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def scan(binding, target, *args):
        if target == "fast":
            return links("workspace/conflict")
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    runtime.symlinks.side_effect = scan
    if budget == "item":
        monkeypatch.setitem(precheck.ITEM_SECONDS, precheck.LINKS, 0.2)
    elif budget == "global":
        monkeypatch.setattr(precheck, "TOTAL_SECONDS", 0.2)
    task = asyncio.create_task(run(counts, targets))
    if budget == "cancel":
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert cancelled.is_set()
        return
    data = await asyncio.wait_for(task, 2)
    item = data["items"][1]
    assert cancelled.is_set() and data["decision"] == item["decision"] == "STOP"
    assert item["execution_status"] == "PARTIAL" and item["reason_code"] == "check_timeout"
    assert item["result"] == dict(instance_count=2, checked_instance_count=1, conflict_count=1,
                                  conflicts=[{"path": "workspace/conflict", "can_ignore": True}])


def test_protected_configuration_cannot_be_ignored():
    item = precheck._conflicts({"results": [links("workspace/config", "openclaw.json", "workspace/*")]}, "openclaw")
    assert all(not c["can_ignore"] for c in item["result"]["conflicts"])
    assert [s["type"] for s in item["solutions"]] == ["MANUAL_FIX"]
