"""Native Host, SQL and HTTP adapters with fake external transports."""

import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import httpx
import pytest
from agentclaw.community.core.base import Base
from agentclaw.community.core.bot_management.addressing import BotAddressResolver
from agentclaw.community.core.skills_pool.models import (
    RegisteredSkillAsset,
    MappingVerificationResult,
    MappingProjectionStatus,
)
from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationSchedulerReadiness,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    L1OpenApiBotDelivery,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.candidates import (
    HostCandidates,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.journal import (
    HostJournal,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.groups import (
    HostGroups,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.service import (
    ProductionCollaborationHost,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.task_bridge import (
    TaskBridge,
)
from agentclaw.community.core.task.repository.models import TaskArtifactModel
from agentclaw.community.core.task.task_runner.client.bcs_http_adapter import (
    BcsHttpAdapter,
)
from .fixtures import install_candidate_hook


class Providers:
    def __init__(self):
        self.sent, self.runs, self.groups, self.group_chats = [], {}, {}, []
        self.pending, self.bad_review = False, False

    def baas(self, request):
        if request.method == "POST":
            body = json.loads(request.content)
            self.sent.append(body)
            key, capability = body["message_id"], body["metadata"]["product_capability"]
            result = "worker started"
            if "dsl-plan" in capability:
                data = json.loads(body["message"].split("\n")[-1])
                result = (
                    {
                        "kind": "finish",
                        "evidence_refs": [a["artifact_id"] for a in data["artifacts"]],
                    }
                    if data["previous_results"]
                    else {
                        "kind": "stage",
                        "objective": "接龙下一棒",
                        "acceptance": ["接龙完成"],
                        "mode": "single",
                        "participants": [data["allowed_bots"][0]],
                    }
                )
            elif "dsl-review" in capability:
                data = json.loads(body["message"].split("\n")[-1])
                result = {
                    "accepted": not self.bad_review,
                    "checks": [
                        {
                            "criterion": c,
                            "passed": not self.bad_review,
                            "artifact_ids": [
                                a["artifact_id"] for a in data["artifacts"]
                            ],
                        }
                        for c in data["acceptance"]
                    ],
                }
            self.runs[key] = {
                "status": "RUNNING" if self.pending else "COMPLETED",
                "session_id": "session-" + key,
                "result": {"content": json.dumps(result, ensure_ascii=False)},
            }
            return httpx.Response(
                200, json={"data": {"message_id": key, "session_id": "session-" + key}}
            )
        return httpx.Response(
            200, json={"data": self.runs[request.url.path.split("/")[-1]]}
        )

    def bcs(self, request):
        path = request.url.path
        if request.method == "POST" and path == "/groups":
            self.groups["g1"] = json.loads(request.content)
            return httpx.Response(
                200, json={"id": "g1", "session_id": "shared-session"}
            )
        if path == "/groups/g1":
            return httpx.Response(200, json=self.groups["g1"])
        if request.method == "POST" and path.endswith("/chat"):
            body = json.loads(request.content)
            self.group_chats.append(body)
            return httpx.Response(
                200,
                json={
                    "session_id": "shared-session",
                    "delivery_results": [
                        {
                            "bot_uuid": body["message"].split()[0][1:],
                            "delivery_type": "send",
                            "success": True,
                        }
                    ],
                },
            )
        raise AssertionError((request.method, path))


@pytest.fixture
def production(runtime):
    h = runtime
    Base.metadata.create_all(h.engine, tables=[TaskArtifactModel.__table__])
    rows = {
        b: {
            "id": i,
            "bot_id": b,
            "entity_id": "entity-" + b,
            "owner_id": "owner-" + b,
            "bot_type": "personal",
            "active_engine": "openclaw",
        }
        for i, b in enumerate(
            ("bot-a", "bot-b", "bot-c", "planner", "reviewer", "sender"), 1
        )
    }
    repository = Mock()
    repository.get_unique_by_id.side_effect = rows.get
    repository.list_matches_by_legacy_locator.side_effect = lambda b, v: (
        [rows[b]] if v in {rows[b]["owner_id"], rows[b]["entity_id"]} else []
    )
    h.reader = Mock()
    h.reader.active_capabilities.return_value = NS(
        skills=tuple(
            RegisteredSkillAsset(
                i, b.skill_name, "center://test/" + b.operation, "skill-" + str(i), "1"
            )
            for i, b in enumerate(h.settings.skills.bindings, 1)
        )
    )
    h.mappings = NS(
        probe=AsyncMock(
            return_value=NS(
                evidence={
                    "supported_mapping_contract_versions": ["skills-pool-mapping-v3"]
                }
            )
        ),
        verify_mappings=AsyncMock(
            return_value=MappingVerificationResult(
                True, MappingProjectionStatus.CONVERGED
            )
        ),
    )
    h.discovery = Mock()
    h.discovery.search_by_keyword.return_value = {
        "items": [
            {
                "bot_uuid": b,
                "visibility": "public",
                "user_visibility": "public",
                "is_online": True,
            }
            for b in ("bot-a", "bot-b", "bot-c")
        ]
    }
    h.candidates = HostCandidates(
        BotAddressResolver(repository), h.discovery, h.reader, h.mappings
    )
    h.journal, h.providers = HostJournal(h.storage), Providers()
    delivery = L1OpenApiBotDelivery(
        base_url="https://baas.example",
        api_key="dummy",
        transport=httpx.MockTransport(h.providers.baas),
    )
    client = httpx.AsyncClient(
        base_url="https://bcs.example", transport=httpx.MockTransport(h.providers.bcs)
    )
    bcs = BcsHttpAdapter(
        NS(base_url="https://bcs.example", token="test", secret="test"),
        http_client=client,
    )
    tokens = Mock()
    tokens.get_token.return_value = "test-participant-token"
    groups = HostGroups(bcs, tokens, h.candidates, h.journal)
    h.host_settings = {
        "command_base_url": "https://gateway.example/backend/api/v1/collaboration/task/dsl",
        "planner_bots": ["planner"],
        "reviewer_bots": ["reviewer"],
        "group_sender_bot": "sender",
    }
    h.host = ProductionCollaborationHost(
        delivery,
        h.candidates,
        h.journal,
        groups,
        CollaborationSchedulerReadiness(True),
        lambda: h.host_settings,
        lambda: True,
    )
    h.dsl.host = h.dsl.worker.host = h.host
    h.bridge = TaskBridge(h.dsl, h.candidates, h.journal)
    install_candidate_hook(h)
    yield h


async def upload(
    h, collet, d, bot, *, request="artifact", content="一心一意 → 意气风发"
):
    return await h.bridge.invoke(
        bot,
        "owner-" + bot,
        {
            "kind": "artifact",
            "collet_id": collet.id,
            "task_id": d["task_id"],
            "attempt_id": d["dispatch_id"],
            "request_id": request,
            "name": "result.md",
            "content": content,
        },
    )


async def report(h, collet, d, bot, event, payload, request="report"):
    return await h.bridge.invoke(
        bot,
        "owner-" + bot,
        {
            "kind": "command",
            "collet_id": collet.id,
            "task_id": d["task_id"],
            "attempt_id": d["dispatch_id"],
            "request_id": request,
            "event": event,
            "payload": payload,
        },
    )
