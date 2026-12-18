from __future__ import annotations

from collections.abc import AsyncIterator

from secbaas.community.api.a2a import (
    A2aGatewayChunk,
    A2aGatewayRequest,
    A2aRunReceipt,
    A2aTaskResult,
)
from secbaas.community.spi.a2a import (
    A2aRemoteClient,
    A2aRunDispatcher,
    A2aTaskManager,
)


class _RemoteClient:
    async def stream(
        self, request: A2aGatewayRequest
    ) -> AsyncIterator[A2aGatewayChunk]:
        yield A2aGatewayChunk("")

    async def close(self) -> None:
        return None


class _RunDispatcher:
    async def dispatch(self, request: A2aGatewayRequest) -> A2aRunReceipt:
        return A2aRunReceipt(
            run_id=request.task_id,
            task_id=request.task_id,
            context_id=request.context_id,
            bot_id=request.tenant,
        )


class _TaskManager:
    def cancel(self, task_id: str) -> bool:
        return False

    async def wait_result(self, task_id: str) -> A2aTaskResult:
        return A2aTaskResult(task_id=task_id, status="COMPLETED")


def test_a2a_remote_client_contract_is_structural() -> None:
    assert isinstance(_RemoteClient(), A2aRemoteClient)


def test_a2a_run_dispatcher_contract_is_structural() -> None:
    assert isinstance(_RunDispatcher(), A2aRunDispatcher)


def test_a2a_task_manager_contract_is_structural() -> None:
    assert isinstance(_TaskManager(), A2aTaskManager)


def test_a2a_request_metadata_defaults_to_empty_map() -> None:
    request = A2aGatewayRequest(
        tenant="bot",
        task_id="run",
        context_id="ctx",
        message="hello",
    )
    assert request.metadata == {}
    # Keep the API shape explicit for callers that inspect metadata.
    assert isinstance(request.metadata, dict)
