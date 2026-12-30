"""Exercise the public Bot runner without any deployment adapter."""

import hashlib
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from avernet_evolution.core.evolution_strategy.local import (
    LocalWorkspace,
    StaticRevision,
)
from agentclaw.community.core.bot_genome.models import RevisionStatus
from agentclaw.community.core.bot_genome.spec_models import (
    GenomeSpec,
    PersonaFile,
    ToolsSpec,
)

from agentclaw.community.core.bot_message_feedback.models import AcBotMessageFeedback
from agentclaw.community.core.repository.implementations.bot_message_feedback import repo
from agentclaw.community.core.evolution_runs.control.bot_evaluation import (
    BotEvalBinding,
    BotEvalPair,
    MountedBotEvaluation,
    _asset_diff,
    check_edits,
)
from agentclaw.community.core.evolution_runs.control.cases import (
    conditions,
    parse_cases,
)
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)


class LocalEvaluation(MountedBotEvaluation):
    def resolve(self, spec):
        return NS(owner_id="owner", entity_type="staff")

    def validate_target(self, gene):
        raise AssertionError("snapshot export does not validate a candidate")

    def open_pair(self, *args):
        raise AssertionError("snapshot export must never open a device")


def test_legacy_case_fingerprint_and_turn_order():
    old = [{"prompt": "help", "keywords": ["details"]}]
    assert conditions(parse_cases(old)) == conditions(old)
    case = {"turns": [" remember ", "recall"], "keywords": ["yes"]}
    parsed = parse_cases([case])
    assert parsed[0]["turns"] == ["remember", "recall"]
    assert conditions(parsed) != conditions(
        parse_cases([dict(case, turns=["recall", "remember"])])
    )


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"turns": []},
        {"turns": [" "]},
        {"turns": ["a"] * 17},
        {"turns": ["a"], "prompt": "b"},
        {"turns": [None]},
        {"prompt": None},
    ],
)
def test_bad_case(bad):
    with pytest.raises(ValueError):
        parse_cases([dict(bad, keywords=["ok"])])


def test_verify_patch_on_host():
    target = "skills/demo/SKILL.md"
    snapshot = NS(allowed_genes=["skills/demo"], revision_ref="base")
    manifest = {"id": "base", "text_files": {target: "digest"}}
    op = NS(op="file.edit", target=target)
    patch = NS(base="base", ops=[op])
    assert check_edits(patch, manifest, snapshot) == ("skills/demo",)
    for bad in (
        [op, op],
        [NS(op="skill.add")],
        [NS(op="file.edit", target="skills/demo/other.md")],
    ):
        with pytest.raises(ValueError):
            check_edits(NS(base="base", ops=bad), manifest, snapshot)


@pytest.mark.parametrize(
    "new_run, entity_id, stored_key",
    [
        (False, "", "target:owner"),
        (True, "", "target:owner"),
        (True, "owner", "target:owner"),
        (True, "original", "target:original"),
        (True, "original", "target:owner"),
        (True, "original", "target"),
    ],
)
@pytest.mark.asyncio
async def test_feedback_is_opt_in_on_upgrade(tmp_path, new_run, entity_id, stored_key, monkeypatch):
    engine = create_engine("sqlite://")
    AcBotMessageFeedback.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(repo, "get_current_env", lambda: "dev")
    feedback = repo.BotMessageFeedbackRepository(NS(orm_session=sessions.begin))
    await feedback.upsert(
        message_id="answer",
        user_id="owner",
        feedback_type="like",
        message_content="a",
        user_message_id="question",
        user_message_content="q",
        bot_id=stored_key,
    )
    ports = Mock()
    evaluation = LocalEvaluation(
        registry=ports,
        chats=ports,
        feedback=ports,
        evaluator_ref="test@1",
        ttl_minutes=60,
        max_duration_s=120,
    )
    reader = ports.get.return_value
    data = b"identity"
    genome = NS(
        persona=[
            NS(type="SOUL.md", digest="sha256:" + hashlib.sha256(data).hexdigest())
        ]
    )
    reader.get_revision.return_value = NS(spec=genome, revision=NS(id="parent", seq=1))
    reader.read_content.return_value = data
    reader.recent_for_user.side_effect = feedback.recent_for_user
    options = {"include_feedback": True, "draft_only": True} if new_run else {}
    spec = BotExperienceSnapshotSpec(
        bot_id="target",
        entity_id=entity_id,
        owner_id="owner",
        actor_id="owner",
        include_sessions=False,
        **options,
    )
    counts = evaluation.export_to_input_dir(spec, tmp_path)
    assert counts["feedback"] == int(new_run)
    if new_run:
        evidence = json.loads((tmp_path / "experience/feedback.jsonl").read_bytes())
        assert evidence["message_content"] == "a" and "user_id" not in evidence
    else:
        reader.recent_for_user.assert_not_called()
    engine.dispose()


def test_multi_asset_diff():
    old = {
        "persona/AGENTS.md": b"a",
        "skills/demo/SKILL.md": b"b",
        "resources/data/kb.md": b"c",
    }
    diff = _asset_diff(old, {k: v + b" changed" for k, v in old.items()})
    for path in old:
        assert f"--- a/{path}".encode() in diff and f"+++ b/{path}".encode() in diff


@pytest.mark.asyncio
async def test_binding_isolates_sessions_and_scores_last_answer():
    class Binding(BotEvalBinding):
        async def exchange(self, *, sandbox_id, session_id, prompt, seed):
            return ("unexpected" if prompt == "swap" else "case-1"), prompt

    binding = Binding(NS(bot_id="bot"), None)

    async def turn(sid, prompt):
        return await binding.send_message(
            bot_id="bot", sandbox_id="test", session_id=sid, prompt=prompt, seed=1
        )

    await turn(None, "first")
    await turn("case-1", "second")
    with pytest.raises(ValueError, match="reused"):
        await turn(None, "other")
    with pytest.raises(ValueError, match="changed"):
        await turn("case-1", "swap")
    transcript = await binding.list_messages(session_id="case-1")
    assert len(transcript) == 4
    assert await binding.score(NS(expected_keywords=["first"]), transcript) == (
        False,
        0.0,
    )
    assert await binding.score(NS(expected_keywords=["Second"]), transcript) == (
        True,
        1.0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("restart", [False, True])
async def test_public_runner_records_pair_only_after_both_bindings_retire(registered, restart):
    """A deployment supplies device operations. It never computes scores or writes report objects."""
    base, candidate = ("sha256:" + c * 64 for c in "ab")
    target = "persona/AGENTS.md"
    old, new = b"old policy\n", b"new policy\n"
    bot = NS(
        bot_id="test", owner_id="owner", bot_type="service", engine_type="openclaw"
    )
    registry = Mock()
    events = []
    revisions, blobs = {}, {}
    for revision, data in [(base, old), (candidate, new)]:
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        blobs[digest] = data
        revisions[revision] = NS(
            spec=GenomeSpec(
                persona=[PersonaFile(type="AGENTS.md", digest=digest)],
                skills=[],
                resources=[],
                tools=ToolsSpec(mcp=[]),
                memory=None,
                script=None,
                engine_config={},
            ),
            revision=NS(id=revision, parent=base, status=RevisionStatus.CANDIDATE),
        )
    registry.get_revision.side_effect = lambda _, revision: revisions[revision]
    registry.read_content.side_effect = lambda _, digest: blobs[digest]
    registry.commit_patch = AsyncMock(return_value=NS(revision=revisions[candidate]))

    generation = 0

    class Binding(BotEvalBinding):
        async def create_environment(self, *args, default_tag, **kwargs):
            assert kwargs["ttl_minutes"] == 1440
            self.tag = default_tag
            self.device_id = f"{default_tag}-{generation}"
            self.version_id = self.binding_id = (
                1 if default_tag.startswith("eval-p-") else 2
            )
            return {"sandbox_id": self.device_id, "binding_id": self.binding_id}

        async def materialize_desired_state(self, sandbox_id, desired_state, content):
            self.policy = content.read(desired_state.identity.entries[0].content.digest)
            events.append(("prepare", self.policy))

        async def exchange(self, *, sandbox_id, session_id, prompt, seed):
            if session_id is None:
                self.current = self.tag + str(len(self.transcripts))
            else:
                assert session_id == self.current
            return self.current, self.policy.decode()

        async def destroy_environment(self, *args, **kwargs):
            events.append(("retire", self.policy))

        async def renew_environment_ttl(self, *args, **kwargs):
            raise AssertionError("unexpected renewal")

    class Runner(MountedBotEvaluation):
        def resolve(self, spec):
            return bot

        def validate_target(self, gene):
            assert gene == target

        @asynccontextmanager
        async def open_pair(self, bot, snapshot, before, after):
            assert before == {target: old} and after == {target: new}
            yield BotEvalPair(Binding(bot, registry), Binding(bot, registry), 12, 7, 30)
            events.append(("closed", None))

    workspace = LocalWorkspace(StaticRevision(base, "1", {target: old.decode()}))
    await workspace.write(target, new)
    patch = await workspace.to_patch(rationale="update", evidence=("episode:1",))
    raw = patch.model_dump_json().encode()
    prefix = "rsi/runs/local/"
    objects = {
        prefix + "input/parent_genome/owner.json": b'{"owner":"owner"}',
        prefix + "input/parent_genome/manifest.json": json.dumps(
            {"id": base, "text_files": {target: hashlib.sha256(old).hexdigest()}}
        ).encode(),
        prefix + "output/candidate/genome_patch.json": raw,
    }

    def write(key, value):
        if not key.endswith("bot-progress.json") and "/eval/recovery/" not in key:
            assert events[-1] == ("closed", None)
        objects[key] = value

    cases = [{"turns": ["remember", "recall"], "keywords": ["new"]}]
    spec = {
        "operator": "owner",
        "strategy_ref": "example/goal@1",
        "evaluator_ref": "test@1",
        "bot_eval_cases": cases,
        "conditions_sha256": conditions(cases),
        "bot_experience": {
            "bot_id": "test",
            "owner_id": "owner",
            "actor_id": "owner",
            "revision_ref": base,
            "allowed_genes": ["persona"],
        },
    }
    row = {
        "id": "local",
        "payload": {
            "spec": spec,
            "candidate": {"patch_sha256": "sha256:" + hashlib.sha256(raw).hexdigest()},
        },
    }
    calls = []

    async def complete(model, system, prompt):
        data = json.loads(prompt)
        assert model == "test-model" and set(data) == {
            "reference",
            "transcript",
            "rubric",
        }
        assert len(data["transcript"]) == 4
        calls.append(data)
        score = 9 if data["transcript"][-1]["content"] == new.decode() else 4
        return json.dumps({"score": score, "reason": "test only"})

    if registered:
        from agentclaw.community.core.evolution_runs.control.bot_catalog import (
            questions,
        )
        from agentclaw.community.core.evolution_runs.control.objects import (
            digest,
            encode,
        )

        rows = questions(
            [{"case_id": str(i), "turns": ["remember", "recall"]} for i in range(80)]
        )
        plan = {
            "protocol": 1,
            "benchmark_ref": "multi@1",
            "evaluator_ref": "quality@1",
            "rule": {
                "kind": "llm_judge",
                "model": "test-model",
                "rubric": "correctness",
                "pass_score": 7,
            },
        }
        spec.update(
            bot_plan=plan,
            bot_eval_cases=rows,
            conditions_sha256=digest(encode([plan, rows])),
        )
    runner = Runner(
        complete=complete,
        registry=NS(get=lambda: registry),
        chats=None,
        feedback=None,
        evaluator_ref="test@1",
        ttl_minutes=1440,
        max_duration_s=120,
    )
    journal = Mock()
    store = NS(read_bytes=objects.get, write_bytes=write)
    if restart:
        import asyncio
        import time
        from uuid import uuid4

        # Persist the pair, then interrupt the worker before sealing the result.
        row.update(scope="bot", state="running", fence="first")
        row["payload"].update(
            phase="eval_queued", mount_state={"eval_deadline_ts": time.time() + 3600}
        )
        current = row

        def move(previous, state, payload):
            nonlocal current
            assert current["fence"] == previous["fence"]
            current = previous | dict(state=state, payload=payload, fence=uuid4().hex)
            return current

        journal.move.side_effect = move
        journal.get.side_effect = lambda *_: current
        original = runner.open_pair
        ready = asyncio.Event()

        @asynccontextmanager
        async def pause(*args):
            async with original(*args) as pair:
                yield pair
            ready.set()
            await asyncio.Event().wait()

        runner.open_pair = pause
        await runner.launch(row, journal, store)
        async with asyncio.timeout(60):
            await ready.wait()
        active_lease = runner._active_leases[row["id"]]
        assert not active_lease.stopping
        await runner.shutdown()
        assert active_lease.stopping and not runner._active_leases
        assert (
            current["state"] == "running"
            and "pair_finished" in current["payload"]["eval_checkpoints"]
        )
        assert current["payload"]["execution_lease"]["until"] == 0
        events.clear()
        generation += 1
        runner.open_pair = original
        await runner.launch(current, journal, store)
        await asyncio.gather(*list(runner.tasks.values()))
        assert current["state"] == "running", current["payload"].get("error")
        assert current["payload"]["eval_completion"]["status"] == "completed"
        registry.commit_patch.assert_awaited_once()
    else:
        await runner.evaluate(row, journal, store)
    assert events == [
        ("prepare", old),
        ("prepare", new),
        ("retire", new),
        ("retire", old),
        ("closed", None),
    ]
    pair = journal.move.call_args.args[2]["bot_eval_pair"]
    assert pair["parent"]["cases"][0]["passed"] is False
    assert pair["candidate"]["cases"][0]["passed"] is True
    assert pair["candidate"]["cases"][0]["turn_count"] == 2
    assert list(objects)[-1] == prefix + "eval/output/result.json"
    first = pair["parent"]["cases"][0]["case_id"]
    sha = pair["conversation_sha256"][first]
    evidence = objects[prefix + "eval/conversations/" + sha + ".json"]
    assert hashlib.sha256(evidence).hexdigest() == sha
    dialogue = json.loads(evidence)
    assert dialogue["baseline"] == [old.decode()] * 2
    assert dialogue["candidate"] == [new.decode()] * 2
    assert len(dialogue["prompts"]) == 2

    if registered:
        assert len(calls) == 160
        assert len(pair["parent"]["cases"]) == 80
        assert pair["candidate"]["cases"][0]["grade"]["score"] == 9
        assert "transcript" not in json.dumps(pair)
        assert journal.move.call_args.args[2]["comparison"]["scored"] == 80
        assert (
            len(
                json.loads(objects[prefix + "eval/bot-progress.json"])["arms"][
                    "parent"
                ]["cases"]
            )
            == 79
        )


@pytest.mark.asyncio
async def test_judge_errors_are_unknown_and_do_not_disclose_provider_responses():
    from agentclaw.community.core.evolution_runs.control.bot_judge import (
        ConversationJudge,
    )

    complete = AsyncMock(
        side_effect=[TimeoutError("sensitive"), '{"score":true,"reason":"sensitive"}']
    )
    judge = ConversationJudge({"rubric": "quality", "model": "test-model"}, complete)
    grade = await judge.grade(NS(metadata={}, turns=("task",)), [{}, {}])
    assert grade == {"error_code": "judge_failed", "attempts": 2}
    complete.side_effect = PermissionError()
    assert (await judge.grade(NS(metadata={}, turns=("task",)), [{}, {}]))[
        "attempts"
    ] == 1
