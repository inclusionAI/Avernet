"""The 409 handoff classes must match what each classified raise site emits.

The stage handoff branches a rejected report on the public 409 ``data.reason``
field, so the value each semantic raise site actually emits is contract: a
dropped or swapped ``reason=`` keyword must fail here, not mislead an executor.
Pure raise sites (candidate_for, _reserve_once) run against minimal duck-typed
snapshots — the production raise path itself executes; allocation and terminal
lifecycle sites run on the real persisted runtime.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabVersionConflict,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
    EventTypeEnum as E,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    FINAL_PHASES,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_controller import (
    MultiRolloutController,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_state import (
    candidate_for,
    stage_rollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_lifecycle import (
    apply_progress,
)

pytestmark = pytest.mark.asyncio


async def test_candidate_classifies_missing_or_revoked_as_historical():
    class NoMulti:
        multi = None

    class Inactive:
        candidates = ()
        phase = "RUNNING"
        generation = 1

    for snapshot in (NoMulti(), SimpleNamespace(multi=Inactive())):
        with pytest.raises(ContextCollabVersionConflict) as missing:
            candidate_for(snapshot, 404)
        assert missing.value.reason == "historical_candidate"

    stale = SimpleNamespace(
        multi=SimpleNamespace(
            candidates=[SimpleNamespace(rollout_id=7, generation=1, incomplete=False)],
            phase="RUNNING",
            generation=2,
        )
    )
    with pytest.raises(ContextCollabVersionConflict) as outside:
        candidate_for(stale, 7, active=True)
    assert outside.value.reason == "historical_candidate"


async def test_reserve_once_classifies_final_phase_as_terminal_controller():
    controller = MultiRolloutController.__new__(MultiRolloutController)
    # Only authorization.check runs before the FINAL_PHASES guard; the rest of
    # the controller is never reached on this raise path.
    controller.authorization = SimpleNamespace(check=lambda *args, **kwargs: None)
    snapshot = SimpleNamespace(
        owner="owner",
        multi=SimpleNamespace(phase=next(iter(FINAL_PHASES)), operation=None),
    )

    with pytest.raises(ContextCollabVersionConflict) as terminal:
        await controller._reserve_once(
            snapshot, "interactive", "key", "payload", "context"
        )
    assert terminal.value.reason == "terminal_controller"


def _failure(saved, stage):
    return ProgressEvent(E.RUN_FAILED, stage.stage_rollout_id, [], [], "worker died")


async def test_apply_progress_classifies_unallocated_failure(created):
    h = created
    saved = h.repository.get_collet(h.collet.id)
    stage = saved.current().stages[0]

    with pytest.raises(ContextCollabVersionConflict) as unallocated:
        apply_progress(saved, _failure(saved, stage))
    assert unallocated.value.reason == "allocation_missing"


async def test_apply_progress_classifies_settled_stage_as_terminal(created):
    h = created
    saved = h.repository.get_collet(h.collet.id)
    first = saved.current().stages[0]
    saved.current().stages[0] = replace(first, status=S.ACCEPTANCE_SUCCEED)

    with pytest.raises(ContextCollabVersionConflict) as settled:
        apply_progress(saved, _failure(saved, saved.current().stages[0]))
    assert settled.value.reason == "terminal_stage"


class _Stage:
    def __init__(self, stage_rollout_id):
        self.stage_rollout_id = stage_rollout_id


class _Rollout:
    def __init__(self, rollout_id, stages):
        self.rollout_id = rollout_id
        self.stages = stages


def _member_snapshot(*, multi=None, current=1):
    return SimpleNamespace(
        multi=multi,
        current_rollout_id=current,
        rollouts=[_Rollout(1, [_Stage(11)]), _Rollout(2, [_Stage(22)])],
    )


async def test_stage_rollout_classifies_membership_rejections_as_historical():
    # A stage id foreign to this runtime is a permanent mismatch, never a
    # retryable revision conflict (the [独立复核] rework counterexample).
    with pytest.raises(ContextCollabVersionConflict) as foreign:
        stage_rollout(_member_snapshot(), 33)
    assert foreign.value.reason == "historical_candidate"

    # Single-rollout superseded generation: the stage belongs to a retained
    # rollout, but that rollout is no longer the current one (RE_DO case).
    with pytest.raises(ContextCollabVersionConflict) as superseded:
        stage_rollout(_member_snapshot(), 22)
    assert superseded.value.reason == "historical_candidate"

    # A current-generation member must still resolve, not raise.
    assert stage_rollout(_member_snapshot(), 11).rollout_id == 1
