"""RSI controls exercise the shared login/Bot gates, fail-closed defaults, and live Backend control paths."""

import asyncio
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from time import time

from avernet_evolution.core.evolution_strategy.image_manifest import (
    StrategyImageManifest,
)
from avernet_evolution.strategy_release import descriptor

from agentclaw.community.adapters.http.openapi_v1.authorization_rules_evolution import (
    BASE,
    OPERATIONS,
)
from agentclaw.community.api.bot_genome_registry_service import GenomeRegistryProtocol
from agentclaw.community.api.evolution_binding_service import (
    EvolutionBindingServiceProtocol,
)
from agentclaw.community.api.evolution_catalog_service import (
    EvolutionCatalogServiceProtocol,
)
from agentclaw.community.core.bot_genome.models import (
    BotRef,
    Provenance,
    ProvenanceKind,
)
from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
from agentclaw.community.core.evolution_runs.protocols import key
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository,
    GenomeRefRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.services.identity import IdentityService
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.evolution_control import (
    BOT,
    ENTITY,
    OWNER,
    headers,
    seed_control,
)
from tests.community.factories.evolution_release import (
    configure_publisher,
    evaluator_release,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)


_PATH_PARAMS = {
    "bot_id": BOT,
    "run_id": "fixture-run",
}

_STRATEGY_IMAGE = "registry.test/plugins/persona-heading@sha256:" + "4" * 64
_EVALUATOR_RELEASE = evaluator_release()
_EVALUATOR_IMAGE = _EVALUATOR_RELEASE["registration"]["runtime"]["image"]
_PARENT_REV = "sha256:" + "b" * 64
_CANDIDATE_REV = "sha256:" + "a" * 64
_BINDING = {
    "id": "smoke",
    "strategy": "examples/add-persona-heading@1.0.0",
    "evaluator": "examples/persona-heading@1.0.0",
    "verification_profile": "persona-heading-smoke@1",
    "budget": {"max_usd": 0, "max_wall_clock_s": 600},
    "allowed_genes": ["persona/SOUL.md"],
}


def _persona_strategy_release() -> dict:
    path = (
        Path(__file__).resolve().parents[4]
        / "evolution/examples/image-strategies/persona-heading/strategy.json"
    )
    return descriptor(
        StrategyImageManifest.model_validate_json(path.read_bytes()),
        _STRATEGY_IMAGE,
        "a" * 40,
    )


def _seed_enabled_control(world) -> None:
    seed_control(world)
    configure_publisher(world)
    config = replace(
        world.get(EvolutionControlConfig),
        builtin_data_tenant=DEFAULT_AVERNET_TENANT,
        smoke_env=get_current_env(),
        smoke_bot=BOT,
        smoke_entity=ENTITY,
        smoke_strategy_image=_STRATEGY_IMAGE,
        smoke_evaluator_image=_EVALUATOR_IMAGE,
    )
    world.injector.binder.bind(EvolutionControlConfig, to=config)
    catalog = world.get(EvolutionCatalogServiceProtocol)
    catalog.register(
        DEFAULT_AVERNET_TENANT,
        "examples",
        "registry.test/plugins",
        "strategy",
        _persona_strategy_release(),
    )
    catalog.register(
        DEFAULT_AVERNET_TENANT,
        "examples",
        "registry.test/evaluators",
        "evaluator",
        _EVALUATOR_RELEASE,
    )


def _seed_submit_ready(world) -> None:
    _seed_enabled_control(world)
    env = get_current_env()
    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        device = f"local_dev_{BOT}"
        bid = world.get(DeviceBindingRepository).insert_binding(
            entity_id=ENTITY,
            entity_type="staff",
            device_id=device,
            device_provider="local",
            env=env,
            device_props={},
            status="ACTIVE",
            apply_reason="rsi endpoint seed",
            applied_by=OWNER,
        )
        world.get(BotRepository).update_by_owner(
            BOT, OWNER, {"device_id": device, "binding_id": bid}
        )
        asyncio.run(
            world.get(IdentityService).write_identity_file(
                "staff",
                ENTITY,
                BOT,
                "SOUL.md",
                "## Notes\nKeep me.\n",
                OWNER,
                engine_type="openclaw",
            )
        )
        bot = BotRef(ENTITY, BOT, OWNER, "openclaw", "personal")
        rec = asyncio.run(
            world.get(GenomeRegistryProtocol).capture(
                bot, created_by=Provenance(ProvenanceKind.USER, OWNER)
            )
        )
        world.get(GenomeRefRepositoryProtocol).move(
            env=env,
            entity_id=ENTITY,
            bot_id=BOT,
            name="active",
            revision_id=rec.revision.revision.id,
            expected_revision_id=None,
            moved_kind="user",
            moved_actor=OWNER,
            run_id=None,
            reason="rsi endpoint seed",
            moved_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    world.get(EvolutionBindingServiceProtocol).replace_binding_draft(
        DEFAULT_AVERNET_TENANT, ENTITY, BOT, OWNER, "", [_BINDING]
    )


def _seed_run_row(world, *, state: str) -> None:
    _seed_enabled_control(world)
    env = get_current_env()
    scope = key(env, DEFAULT_AVERNET_TENANT, ENTITY, BOT)
    now = int(time())
    payload = {
        "binding_id": "smoke",
        "binding_etag": "etag-1",
        "strategy": {
            "ref": _BINDING["strategy"],
            "image": _STRATEGY_IMAGE,
        },
        "evaluator": {
            "ref": _BINDING["evaluator"],
            "image": _EVALUATOR_IMAGE,
        },
        "profile": _BINDING["verification_profile"],
        "model": "",
        "budget": _BINDING["budget"],
        "parent": _PARENT_REV,
        "scope": {"targets": ["persona/SOUL.md"], "ops": ["file.edit"]},
        "bot": asdict(
            BotRef(ENTITY, BOT, OWNER, "openclaw", "personal", "staff")
        ),
        "operator": OWNER,
        "scores": {"parent": 0.0, "candidate": 1.0} if state == "completed" else {},
        "stage": "candidate" if state == "completed" else "parent",
        "events": [
            {
                "id": 1,
                "at": datetime.now(timezone.utc).isoformat(),
                "kind": "sandbox_completed",
                "authority": "arca-sandbox",
                "sandbox_id": "sb-fixture",
                "details": {
                    "stage": "parent",
                    "cleanup": "destroyed",
                    "job_id": "fixture-run_parent",
                    "image": _EVALUATOR_IMAGE.rsplit("@", 1)[1],
                },
            }
        ],
        "candidate": {
            "candidate_id": "sha256:" + "c" * 64,
            "revision": _CANDIDATE_REV,
            "verdict": "improved" if state == "completed" else None,
        },
        **({"verdict": "improved"} if state == "completed" else {}),
    }
    with world.get(DatabasePlugin).transactional_orm_session() as s:
        s.add(
            EvolutionRunModel(
                id="fixture-run",
                scope=scope,
                submission=key(scope, OWNER, "fixture-seed"),
                fingerprint=key({"binding_id": "smoke"}),
                created=now,
                deadline=now + 600,
                state=state,
                fence="fixture-fence",
                payload=payload,
            )
        )


def _seed_queued_run(world) -> None:
    _seed_run_row(world, state="queued")


def _seed_completed_run(world) -> None:
    _seed_run_row(world, state="completed")


def _declare():
    """The framework owns invocation of each declared endpoint."""


_REVIEW = dict(decision="approve", reason="checked", revision=_CANDIDATE_REV,
               expected_parent=_PARENT_REV)

for _method, _suffix in OPERATIONS:
    if _suffix == "/evaluators":  # Backend only; covered in test_evolution_publisher.
        continue
    _payload = None
    if _method == "PUT":
        _payload = {"bindings": []}
    elif _suffix.endswith("/review"):
        _payload = _REVIEW
    elif _method == "POST":
        _payload = (
            {"binding_id": "fixture-binding"}
            if _suffix == "/runs"
            else {"reason": "fixture cancel"}
        )
    for _allowed in (True, False):
        endpoint_test(
            method=_method,
            path=BASE + _suffix,
            scenario="rsi_control_disabled_without_configuration"
            if _allowed
            else "rsi_control_requires_system_login",
            input=CaseInput(
                path_params=_PATH_PARAMS,
                query_params={"entity_id": ENTITY, "user_id": OWNER},
                headers=headers() if _allowed else {},
                json_body=_payload,
            ),
            seed=seed_control,
            expect=ExpectError(status=503 if _allowed else 401),
        )(_declare)


for _method, _suffix, _body in (
    ("GET", "/bindings", None),
    ("PUT", "/bindings", {"bindings": []}),
    ("POST", "/runs", {"binding_id": "test"}),
    ("POST", "/runs/{run_id}/review", _REVIEW),
):
    endpoint_test(
        method=_method,
        path=BASE + _suffix,
        scenario="authenticated_nonmember_cannot_access_rsi",
        input=CaseInput(
            path_params=_PATH_PARAMS,
            query_params={"entity_id": ENTITY, "user_id": "outsider"},
            headers=headers("outsider"),
            json_body=_body,
        ),
        seed=seed_control,
        # The shared Bot gate conceals other users' Bots.
        expect=ExpectError(status=404),
    )(_declare)


_QUERY = {"entity_id": ENTITY, "user_id": OWNER}


@endpoint_test(
    method="GET",
    path=f"{BASE}/strategies",
    scenario="rsi_lists_registered_strategies",
    input=CaseInput(path_params={"bot_id": BOT}, query_params=_QUERY, headers=headers()),
    seed=_seed_enabled_control,
    expect=ExpectSuccess(status=200),
)
def test_list_strategies_ok(): ...


@endpoint_test(
    method="GET",
    path=f"{BASE}/bindings",
    scenario="rsi_reads_binding_draft",
    input=CaseInput(path_params={"bot_id": BOT}, query_params=_QUERY, headers=headers()),
    seed=_seed_enabled_control,
    expect=ExpectSuccess(status=200, json_contains={"data": {"bindings": []}}),
)
def test_get_bindings_ok(): ...


@endpoint_test(
    method="PUT",
    path=f"{BASE}/bindings",
    scenario="rsi_saves_binding_draft",
    input=CaseInput(
        path_params={"bot_id": BOT},
        query_params=_QUERY,
        headers=headers() | {"If-Match": '""'},
        json_body={"bindings": [_BINDING]},
    ),
    seed=_seed_enabled_control,
    expect=ExpectSuccess(status=200),
)
def test_put_bindings_ok(): ...


@endpoint_test(
    method="POST",
    path=f"{BASE}/runs",
    scenario="rsi_submits_offline_run",
    input=CaseInput(
        path_params={"bot_id": BOT},
        query_params=_QUERY,
        headers=headers(),
        json_body={"binding_id": "smoke"},
    ),
    seed=_seed_submit_ready,
    expect=ExpectSuccess(status=202),
)
def test_submit_run_ok(): ...


@endpoint_test(
    method="GET",
    path=f"{BASE}/runs",
    scenario="rsi_lists_runs",
    input=CaseInput(path_params={"bot_id": BOT}, query_params=_QUERY, headers=headers()),
    seed=_seed_queued_run,
    expect=ExpectSuccess(status=200, json_contains={"data": {"total": 1}}),
)
def test_list_runs_ok(): ...


@endpoint_test(
    method="GET",
    path=f"{BASE}/runs/{{run_id}}",
    scenario="rsi_reads_run_detail",
    input=CaseInput(path_params=_PATH_PARAMS, query_params=_QUERY, headers=headers()),
    seed=_seed_queued_run,
    expect=ExpectSuccess(status=200, json_contains={"data": {"run": {"id": "fixture-run"}}}),
)
def test_get_run_ok(): ...


@endpoint_test(
    method="POST",
    path=f"{BASE}/runs/{{run_id}}:cancel",
    scenario="rsi_cancels_queued_run",
    input=CaseInput(
        path_params=_PATH_PARAMS,
        query_params=_QUERY,
        headers=headers(),
        json_body={"reason": "operator cancel"},
    ),
    seed=_seed_queued_run,
    expect=ExpectSuccess(
        status=200, json_contains={"data": {"run": {"id": "fixture-run", "status": "cancelled"}}}
    ),
)
def test_cancel_run_ok(): ...


@endpoint_test(
    method="POST",
    path=f"{BASE}/runs/{{run_id}}/review",
    scenario="rsi_owner_records_review_decision",
    input=CaseInput(
        path_params=_PATH_PARAMS,
        query_params=_QUERY,
        headers=headers(),
        json_body={
            "decision": "reject",
            "reason": "keep current persona",
            "revision": _CANDIDATE_REV,
            "expected_parent": _PARENT_REV,
        },
    ),
    seed=_seed_completed_run,
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"review": {"decision": "reject"}, "promotion": None}},
    ),
)
def test_review_run_ok(): ...


@endpoint_test(
    method="GET",
    path=f"{BASE}/runs/{{run_id}}/candidates",
    scenario="rsi_lists_run_candidates",
    input=CaseInput(path_params=_PATH_PARAMS, query_params=_QUERY, headers=headers()),
    seed=_seed_queued_run,
    expect=ExpectSuccess(
        status=200,
        json_contains={"data": {"candidates": [{"revision": _CANDIDATE_REV}]}},
    ),
)
def test_list_candidates_ok(): ...


@endpoint_test(
    method="GET",
    path=f"{BASE}/runs/{{run_id}}/evidence",
    scenario="rsi_reads_run_evidence",
    input=CaseInput(path_params=_PATH_PARAMS, query_params=_QUERY, headers=headers()),
    seed=_seed_queued_run,
    expect=ExpectSuccess(status=200, json_contains={"data": {"next_cursor": 1}}),
)
def test_get_evidence_ok(): ...


@endpoint_test(
    method="GET",
    path=f"{BASE}/runs/{{run_id}}/strategy-output",
    scenario="rsi_reads_strategy_output",
    input=CaseInput(path_params=_PATH_PARAMS, query_params=_QUERY, headers=headers()),
    seed=_seed_queued_run,
    expect=ExpectSuccess(status=200, json_contains={"data": {"output": None}}),
)
def test_get_strategy_output_ok(): ...
