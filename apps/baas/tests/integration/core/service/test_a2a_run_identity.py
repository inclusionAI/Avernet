from uuid import uuid4

import pytest

from secbaas.community.api.a2a import A2aGatewayRequest


@pytest.mark.integration
@pytest.mark.asyncio
async def test_task_id_addresses_run_queue_and_events(bootstrap_init) -> None:
    services = bootstrap_init.services()
    dispatcher = services.a2a_run_dispatcher()
    engine = services.a2a_task_engine()
    queue = bootstrap_init.repository.bot_run_queue_repository()
    task_id = str(uuid4())
    context_id = str(uuid4())

    receipt = await dispatcher.dispatch(
        A2aGatewayRequest(
            tenant=uuid4().hex,
            task_id=task_id,
            context_id=context_id,
            message="hello",
        )
    )

    assert receipt.task_id == receipt.run_id == task_id
    assert engine.get(task_id)["run_id"] == task_id
    queued = queue.get_by_run_id(task_id)
    assert queued is not None and queued.session_id == context_id
    assert engine.cancel(task_id)
    assert queue.is_abort_requested(task_id)
    result = await engine.wait_result(task_id, timeout_seconds=1)
    assert result.task_id == task_id and result.status == "ABORTED"
    events = engine.get_events(task_id)
    assert [event.chunk_type for event in events] == ["A2A_TASK", "A2A_TERM"]
    assert all(event.payload["task_id"] == task_id for event in events)
