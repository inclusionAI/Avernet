from datetime import datetime, timedelta, timezone

from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery import (
    HealthVerdict,
    SessionCheckpoint,
    followup_decision,
    recovery_scan_due,
    shows_new_work,
)


NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)


def checkpoint(*, run="run-1", seq=10, digest="same", work=1):
    return SessionCheckpoint(
        run_id=run,
        runtime_state="running",
        last_event_seq=seq,
        message_digest=digest,
        work_message_count=work,
    )


def test_recovery_scan_starts_strictly_after_one_hour():
    assert not recovery_scan_due(NOW, NOW - timedelta(hours=1))
    assert recovery_scan_due(NOW, NOW - timedelta(hours=1, seconds=1))


def test_followup_requires_new_runtime_and_work_evidence():
    baseline = checkpoint()
    assert not shows_new_work(baseline, checkpoint(seq=11, digest="same"))
    assert not shows_new_work(baseline, checkpoint(seq=10, digest="changed", work=2))
    assert shows_new_work(baseline, checkpoint(seq=11, digest="changed", work=2))
    assert shows_new_work(
        baseline,
        checkpoint(run="run-2", seq=1, digest="successor", work=1),
    )


def test_third_failed_intervention_blocks_only_after_its_followup():
    assert followup_decision(1, HealthVerdict.STALLED_RECOVERABLE) == "retry"
    assert followup_decision(2, HealthVerdict.STALLED_NEEDS_REPLAN) == "retry"
    assert followup_decision(3, HealthVerdict.STALLED_RECOVERABLE) == "block"
    assert followup_decision(3, HealthVerdict.INCONCLUSIVE) == "recheck"
    assert followup_decision(3, HealthVerdict.HEALTHY_PROGRESSING) == "recovered"
