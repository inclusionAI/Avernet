"""Contract tests for P1-1 BaasEvalEnvRuntime: GenomeCompiler materialization, TTL renewal, checkpointing, and admission guard."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest
from avernet_evolution.core.evolution_verify.rsi_gate import (
    GateVerdict,
    evaluate_conservative_gate,
)

from agentclaw.community.core.apply_engine.desired_state import DesiredState
from agentclaw.community.core.bot_genome.spec_models import (
    GenomeSpec,
    LocalSkill,
    PersonaFile,
    ToolsSpec,
)
from agentclaw.community.core.evolution_runs.baas_eval_env_runtime import (
    BaasEvalEnvRuntime,
    assert_bot_eval_env_supported,
)
from agentclaw.community.core.evolution_runs.eval_runtime_protocol import (
    EvalCase,
    EvalTargetRequest,
    UnsupportedEvalTargetError,
)

_COND = "7" * 64


class _BlobStore:
    def __init__(self) -> None:
        self._blobs: dict[str, bytes] = {}

    def put(self, data: bytes) -> str:
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        self._blobs[digest] = data
        return digest

    def read(self, digest: str) -> bytes:
        return self._blobs[digest]


class _FakeSpecLoader:
    def __init__(self, specs: dict[str, GenomeSpec], store: _BlobStore) -> None:
        self._specs = specs
        self._store = store

    def load_revision(self, revision_id: str) -> tuple[GenomeSpec, _BlobStore]:
        return self._specs[revision_id], self._store


class _FakeProvisioner:
    def __init__(self) -> None:
        self.created_tags: list[tuple[str, int]] = []
        self.renewals: list[tuple[str, int]] = []
        self.destroyed: list[tuple[str, str]] = []
        self.materialized_agents_md: list[str] = []
        self.current_agents_md: str = ""

    async def create_environment(
        self,
        bot_id: str,
        bot_version: str,
        *,
        actor_id: str,
        owner_id: str,
        default_tag: str,
        ttl_minutes: int,
    ) -> dict[str, Any]:
        self.created_tags.append((default_tag, ttl_minutes))
        return {"sandbox_id": f"eval-sb-{default_tag}"}

    async def renew_environment_ttl(self, sandbox_id: str, ttl_minutes: int) -> None:
        self.renewals.append((sandbox_id, ttl_minutes))

    async def destroy_environment(
        self,
        bot_id: str,
        bot_version: str,
        *,
        actor_id: str,
        owner_id: str,
        default_tag: str,
        reason: str,
    ) -> None:
        self.destroyed.append((default_tag, reason))

    async def materialize_desired_state(
        self,
        sandbox_id: str,
        desired_state: DesiredState,
        content: _BlobStore,
    ) -> None:
        for ident in desired_state.identity.entries:
            if ident.type == "AGENTS.md":
                text = content.read(ident.content.digest).decode("utf-8")
                self.current_agents_md = text
                self.materialized_agents_md.append(text)


class _FakeSessionApi:
    def __init__(self, provisioner: _FakeProvisioner) -> None:
        self._provisioner = provisioner
        self._sessions: dict[str, list[dict[str, str]]] = {}
        self.send_count = 0

    async def send_message(
        self,
        *,
        bot_id: str,
        sandbox_id: str,
        session_id: str | None,
        prompt: str,
        seed: int,
    ) -> dict[str, Any]:
        self.send_count += 1
        sid = session_id or f"sess-{self.send_count}"
        history = self._sessions.setdefault(sid, [])
        history.append({"role": "user", "content": prompt})
        reply = (
            "PASS: structured checklist applied"
            if "Always reply with structured checklist"
            in self._provisioner.current_agents_md
            else "plain reply"
        )
        history.append({"role": "assistant", "content": reply})
        return {"session_id": sid, "reply": reply}

    async def list_messages(self, *, session_id: str) -> list[dict[str, str]]:
        return list(self._sessions[session_id])


class _KeywordScorer:
    async def score(
        self, case: EvalCase, transcript: tuple[dict[str, str], ...]
    ) -> tuple[bool, float]:
        assistant_text = " ".join(
            m["content"] for m in transcript if m.get("role") == "assistant"
        )
        passed = all(kw in assistant_text for kw in case.expected_keywords)
        return passed, (1.0 if passed else 0.0)


def test_baas_eval_env_admission_guard_rejects_unsupported_targets() -> None:
    assert_bot_eval_env_supported("service", "openclaw")
    with pytest.raises(UnsupportedEvalTargetError, match="bot_type"):
        assert_bot_eval_env_supported("desktop", "openclaw")
    with pytest.raises(UnsupportedEvalTargetError, match="engine_type"):
        assert_bot_eval_env_supported("service", "hermes")
    with pytest.raises(UnsupportedEvalTargetError, match="engine_type"):
        assert_bot_eval_env_supported("service", "aicoding")


def test_baas_eval_env_runtime_materializes_genome_renews_ttl_checkpoints_and_passes_gate(
    tmp_path: Path,
) -> None:
    store = _BlobStore()
    skill_digest = store.put(b"skill-tree-bytes")
    parent_agents_digest = store.put(b"# Agents\nBasic assistant.\n")
    cand_agents_digest = store.put(
        b"# Agents\nAlways reply with structured checklist.\n"
    )

    parent_spec = GenomeSpec(
        persona=(PersonaFile(type="AGENTS.md", digest=parent_agents_digest),),
        skills=(LocalSkill(name="triage", origin="local", digest=skill_digest),),
        resources=(),
        tools=ToolsSpec(mcp=()),
        memory=None,
        script=None,
        engine_config={},
    )
    cand_spec = GenomeSpec(
        persona=(PersonaFile(type="AGENTS.md", digest=cand_agents_digest),),
        skills=(LocalSkill(name="triage", origin="local", digest=skill_digest),),
        resources=(),
        tools=ToolsSpec(mcp=()),
        memory=None,
        script=None,
        engine_config={},
    )

    provisioner = _FakeProvisioner()
    session_api = _FakeSessionApi(provisioner)
    runtime = BaasEvalEnvRuntime(
        provisioner=provisioner,
        spec_loader=_FakeSpecLoader(
            {"rev-parent": parent_spec, "rev-cand": cand_spec}, store
        ),
        session_api=session_api,
        scorer=_KeywordScorer(),
        renew_every_n_cases=2,
    )

    cases = (
        EvalCase(
            "c1", ("Help triage bug 1", "Give next step"), ("structured checklist",)
        ),
        EvalCase("c2", ("Help triage bug 2",), ("structured checklist",)),
        EvalCase("c3", ("Help triage bug 3",), ("structured checklist",)),
    )
    req = EvalTargetRequest(
        run_id="run_p1_01",
        bot_id="bot_service_1",
        owner_id="owner_1",
        actor_id="owner_1",
        bot_version="v1",
        bot_type="service",
        engine_type="openclaw",
        parent_revision_id="rev-parent",
        candidate_revision_id="rev-cand",
        cases=cases,
        conditions_sha256=_COND,
        ttl_minutes=720,
        checkpoint_dir=tmp_path / "ckpt",
    )

    report = asyncio.run(runtime.evaluate(req))
    assert provisioner.created_tags == [("rsi-eval-run_p1_01", 720)]
    assert (
        len(provisioner.renewals) == 2
    )  # renewed once per revision at case 3 (every 2 cases)
    assert provisioner.destroyed == [
        ("rsi-eval-run_p1_01", "rsi_eval_complete:run_p1_01")
    ]
    assert len(provisioner.materialized_agents_md) == 2
    assert report.comparable is True
    assert report.in_scope_regression_count == 0
    assert report.in_scope_resolved_delta == 3

    decision = evaluate_conservative_gate(report)
    assert decision.verdict is GateVerdict.PASS

    # Re-running with same checkpoint_dir must skip all Open API calls via checkpoint resume.
    calls_before = session_api.send_count
    report2 = asyncio.run(runtime.evaluate(req))
    assert session_api.send_count == calls_before
    assert report2.in_scope_resolved_delta == 3


def test_baas_eval_env_runtime_always_destroys_on_materialization_failure() -> None:
    store = _BlobStore()
    provisioner = _FakeProvisioner()

    class _ExplodingLoader:
        def load_revision(self, revision_id: str):
            raise RuntimeError("boom")

    runtime = BaasEvalEnvRuntime(
        provisioner=provisioner,
        spec_loader=_ExplodingLoader(),
        session_api=_FakeSessionApi(provisioner),
        scorer=_KeywordScorer(),
    )
    req = EvalTargetRequest(
        run_id="run_p1_fail",
        bot_id="bot_service_1",
        owner_id="owner_1",
        actor_id="owner_1",
        bot_version="v1",
        bot_type="service",
        engine_type="openclaw",
        parent_revision_id="rev-p",
        candidate_revision_id="rev-c",
        cases=(EvalCase("c1", ("hi",)),),
        conditions_sha256=_COND,
    )
    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(runtime.evaluate(req))
    assert provisioner.destroyed == [
        ("rsi-eval-run_p1_fail", "rsi_eval_complete:run_p1_fail")
    ]
    assert store is not None


@pytest.mark.parametrize("fault", ["", "shared_device", "shared_binding", "shared_session", "cancel"])
def test_isolated_pair_lifetime_and_parallel_sessions(fault: str) -> None:
    events: list[str] = []
    store = _BlobStore()
    specs = {
        name: GenomeSpec(
            persona=(PersonaFile(type="AGENTS.md", digest=store.put(content)),),
            skills=(),
            resources=(),
            tools=ToolsSpec(mcp=()),
            memory=None,
            script=None,
            engine_config={},
        )
        for name, content in (
            ("parent", b"plain"),
            ("child", b"Always reply with structured checklist"),
        )
    }
    request = EvalTargetRequest(
        run_id="pair-test",
        bot_id="service",
        owner_id="owner",
        actor_id="owner",
        bot_version="v1",
        bot_type="service",
        engine_type="openclaw",
        parent_revision_id="parent",
        candidate_revision_id="child",
        cases=(EvalCase("one", ("help",), ("structured checklist",)),),
        conditions_sha256=_COND,
    )

    async def run() -> None:
        both = asyncio.Event()

        class Slot(_FakeProvisioner):
            async def create_environment(self, *args, **kwargs):
                tag = kwargs["default_tag"]
                role = tag.split("-")[1]
                events.append(f"create-{role}")
                return {
                    "sandbox_id": "same" if fault == "shared_device" else tag,
                    "binding_id": 1 if role == "p" or fault == "shared_binding" else 2,
                }

            async def destroy_environment(self, *args, **kwargs):
                events.append("release-" + kwargs["default_tag"].split("-")[1])

        class Session(_FakeSessionApi):
            async def send_message(self, **kwargs):
                events.append("send")
                if events.count("send") == 2:
                    both.set()
                await both.wait()
                if fault == "cancel":
                    await asyncio.Event().wait()
                return await super().send_message(**kwargs)

        def runtime(offset: int) -> BaasEvalEnvRuntime:
            slot = Slot()
            session = Session(slot)
            session.send_count = 0 if fault == "shared_session" else offset
            return BaasEvalEnvRuntime(
                provisioner=slot,
                session_api=session,
                spec_loader=_FakeSpecLoader(specs, store),
                scorer=_KeywordScorer(),
            )

        async with asyncio.timeout(3):
            task = asyncio.create_task(
                runtime(0).evaluate_isolated_pair(request, runtime(10))
            )
            if fault == "cancel":
                await both.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            elif fault == "shared_session":
                with pytest.raises(ValueError, match="reused paired evaluation session"):
                    await task
            elif fault:
                with pytest.raises(ValueError, match="shared evaluation"):
                    await task
                assert "send" not in events
            else:
                report, parent, child = await task
                assert not parent[0].passed and child[0].passed
                assert report.in_scope_resolved_delta == 1
                assert events[2:4] == ["send", "send"]

    asyncio.run(run())
    assert events[:2] == ["create-p", "create-c"]
    assert events[-2:] == ["release-c", "release-p"]
