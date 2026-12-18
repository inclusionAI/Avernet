"""History is consumable with old, cold and warm adapter metadata."""

import pytest

from tests.community.core.cron.services.test_cron_targeted_operations import service


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [{}, {"input": None}, {"input": "last seen"}])
async def test_history_input_is_advisory(metadata):
    relay = service()
    runs = [{"job_id": "job", "status": "ok"}]
    relay._transport.invoke.return_value = {
        "success": True,
        "data": {**metadata, "runs": runs},
    }
    response = await relay.get_cron_runs(
        bot_id="bot",
        user_id="owner",
        nick_name="Owner",
        task_id="job",
        runtime_stage="draft",
        device_uuid="instance-a",
        authenticated_user_id="owner",
    )
    assert response["data"]["runs"] == runs
    assert response["data"].get("input") == metadata.get("input")
    relay._transport.invoke.assert_awaited_once()
