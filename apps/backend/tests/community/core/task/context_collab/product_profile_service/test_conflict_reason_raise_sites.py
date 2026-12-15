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
