"""SQL receipt fencing and the owner-scoped evidence read path."""

import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.evolution_runs.control.bot_evidence import (
    store_conversations,
)
from agentclaw.community.core.evolution_runs.control.objects import digest, encode
from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
from agentclaw.community.core.evolution_runs.protocols import RunConflict
from agentclaw.community.core.repository.implementations.evolution_runs import (
    SqlRunJournal,
)
from agentclaw.community.core.evolution_runs.control.protocols import Actor
from .test_mounted_http import api as api


def test_sql_delivery_fences_old_workers_after_execution_deadline():
    engine = create_engine("sqlite://")
    EvolutionRunModel.__table__.create(engine)
    sessions = sessionmaker(engine)
    journal = SqlRunJournal(
        NS(orm_session=sessions, transactional_orm_session=sessions.begin)
    )
    rid = journal.submit("bot", "submission", "fp", {}, 60)
    pending = journal.get("bot", rid)
    with pytest.raises(RunConflict):
        journal.record_delivery(pending, {"status": "queued"})
    row = journal.move(pending, "completed", {"evidence": {"hash": "frozen"}})
    with sessions.begin() as session:
        session.get(EvolutionRunModel, rid).deadline = 1
    journal.record_review(row, {"decision": "approve"})
    reviewed = journal.get("bot", rid)
    queued = journal.record_delivery(reviewed, {"status": "queued"})
    applying = journal.record_delivery(queued, {"status": "applying"})
    with pytest.raises(RunConflict):
        journal.record_delivery(queued, {"status": "failed"})
    journal.record_delivery(applying, {"status": "draft"})
    with pytest.raises(RunConflict):
        journal.record_delivery(applying, {"status": "recovery_required"})
    assert journal.get("bot", rid)["payload"] == {
        "review": {"decision": "approve"},
        "delivery": {"status": "draft"},
        "evidence": {"hash": "frozen"},
    }


def seed(api):
    spec = dict(
        bot_experience={"bot_id": "target", "owner_id": "user", "draft_only": True},
        api={
            "owner": "user",
            "environment": "local",
            "tenant": api.service.tenant,
            "request": {
                "target": {"kind": "bot"},
                "evaluation": {"profile_ref": "keywords", "cases": [{}]},
            },
            "release_id": "release",
        },
        strategy_ref="test@1",
        conditions_sha256="test",
    )
    pair = {
        name: {"cases": [{"case_id": "0", "passed": value}]}
        for name, value in (("parent", False), ("candidate", True))
    }
    p = {
        "spec": spec,
        "phase": "completed",
        "bot_eval_pair": pair,
        "delivery": {"status": "draft", "editor_verified": True},
        "candidate": {"patch_sha256": "test"},
    }
    api.journal["trial"] = dict(
        id="trial",
        scope=api.policy.scopes["bot"],
        state="completed",
        created=1,
        deadline=2,
        payload=p,
    )
    return p


def test_owner_strategy_slots_and_untruncated_report(api):
    p = seed(api)
    prefix = "rsi/runs/trial/"
    key = prefix + "output/artifacts/report.md"
    report = ("a" * 70000 + "end").encode()
    api.storage[key] = report
    p["report_sha256"] = "sha256:" + digest(report)
    assert "report_md" not in p
    for slot, content in enumerate(("first", "final")):
        api.storage[prefix + f"strategy-chat/{slot}.result"] = encode(
            {"content": content, "bot": "private", "token": "hidden"}
        )
    route = "/runs/trial/strategy-output"
    result = api.request("GET", route)
    assert result["final_reply"] == "final" and result["report_md"] == report.decode()
    assert [r["content"] for r in result["replies"]] == ["first", "final"]
    assert "private" not in json.dumps(result)
    api.caller.user_id = "other"
    api.request("GET", route, 404)
    api.caller.user_id = "user"
    api.storage[key] = b"tampered"
    api.request("GET", route, 503)


@pytest.mark.asyncio
async def test_scoped_case_detail_only_and_missing_or_corrupt_evidence(api):
    p = seed(api)
    route = "/evaluations/trial/cases"
    assert "conversation" not in api.request("GET", route + "/0")
    case = NS(case_id="0", turns=("first", "next"))
    one = NS(
        case_id="0",
        error=None,
        transcript=[
            {"role": "assistant", "content": "hello"},
            {"role": "assistant", "content": "Bearer dummy"},
        ],
    )
    two = NS(case_id="0", error="timeout", transcript=[])
    store = NS(write_bytes=api.storage.__setitem__, read_bytes=api.storage.get)
    index = await store_conversations(store, "trial", [case], [one], [two])
    p["bot_eval_pair"]["conversation_sha256"] = index
    key = "rsi/runs/trial/eval/conversations/" + index["0"] + ".json"
    assert digest(api.storage[key]) == index["0"]
    assert "hello" not in json.dumps(p)
    got = api.request("GET", route + "/0")
    assert got["conversation"] == {
        "prompts": ["first", "next"],
        "baseline": ["hello", "[REDACTED]"],
        "candidate": [],
    }
    assert "conversation" not in api.request("GET", route)["items"][0]
    api.caller.user_id = "other"
    api.request("GET", route + "/0", 404)
    api.caller.user_id = "user"
    api.request("GET", route + "/1", 404)
    api.storage[key] = b"wrong"
    api.request("GET", route + "/0", 503)
    del api.storage[key]
    api.request("GET", route + "/0", 503)
    store.read_bytes = Mock(return_value=None)
    with pytest.raises(ValueError, match="readback"):
        await store_conversations(store, "trial", [case], [one], [two])


def test_sql_status_is_consistent_without_receipt_objects(api):
    p = seed(api)
    root = "/runs/trial"
    assert api.request("GET", root + "/delivery")["status"] == "draft"
    assert api.request("GET", "/runs")["items"][0]["delivery_status"] == "draft"
    for url in (
        root,
        root + "/result",
        "/evaluations/trial",
        "/evaluations/trial/comparison",
    ):
        assert api.request("GET", url)["delivery_status"] == "draft"
    p["review"] = {"evaluation_id": "second"}
    child = dict(
        api.journal["trial"],
        id="second",
        payload=p
        | {
            "spec": p["spec"] | {"api": p["spec"]["api"] | {"parent_run_id": "trial"}},
            "delivery": None,
        },
    )
    api.journal["second"] = child
    assert api.request("GET", "/evaluations/second")["delivery_status"] == "draft"
    p["review"] = {"evaluation_id": "trial"}
    assert api.request("GET", "/evaluations/second")["delivery_status"] == "not_started"


@pytest.mark.parametrize("state", ["queued", "applying", "draft"])
def test_import_old_receipt_once(api, state):
    p = seed(api)
    p.pop("delivery")
    p["review"] = {"decision": "approve"}
    ctx = api.service.context(Actor(api.service.tenant, "user"))
    job = {"attempt": "abc", "status": "queued"}
    ctx.objects.write("draft-requests/trial", job)
    if state == "applying":
        ctx.objects.write("draft-results/abc", job | {"status": state})
    if state == "draft":
        ctx.objects.write(
            "deliveries/trial", job | {"status": state, "editor_verified": True}
        )

    def save(row, receipt):
        row["payload"]["delivery"] = receipt
        return row

    api.journal.record_delivery = Mock(side_effect=save)
    assert api.request("GET", "/runs/trial/delivery")["status"] == state
    api.storage.clear()
    assert api.request("GET", "/runs")["items"][0]["delivery_status"] == state
    api.journal.record_delivery.assert_called_once()


def test_legacy_journal_reads_old_receipt_but_never_queues_an_unfenced_write(api):
    from agentclaw.community.core.evolution_runs.control.draft_jobs import submit_draft
    from agentclaw.community.core.evolution_runs.control.protocols import Rejected

    p = seed(api)
    p.pop("delivery")
    p["review"] = {"decision": "approve"}
    ctx = api.service.context(Actor(api.service.tenant, "user"))
    ctx.objects.write("deliveries/trial", {"status": "draft", "editor_verified": True})
    assert api.request("GET", "/runs/trial/delivery")["status"] == "draft"
    assert "delivery" not in p
    ctx.draft_queue = Mock()
    with pytest.raises(Rejected, match="draft_journal_unavailable"):
        submit_draft(ctx, api.journal["trial"], p["review"], "key")
    ctx.draft_queue.assert_not_called()
