"""Function-scoped inputs. Simulator-specific persistence stays in its pytest plugin."""

import uuid

import pytest


@pytest.fixture(scope="session")
def simulator_data(pytestconfig):
    """Standalone installations can still supply their own read-only baseline."""
    return pytestconfig.pluginmanager.get_plugin("avernet_simulator_fixtures")


@pytest.fixture
def gateway_app_key(simulator_data, baseline, resource_registry, sim_api):
    if simulator_data is None:
        return baseline("SIM_TEST_APP_API_KEY")
    return simulator_data.application(resource_registry, sim_api.staff_id)


@pytest.fixture
def trace_id(simulator_data, baseline, request, resource_registry, sim_api):
    if simulator_data is None:
        return baseline("SIM_TEST_TRACE_ID")
    bot = request.getfixturevalue("golden_bot_path").rsplit("/", 1)[1]
    return simulator_data.trace(resource_registry, sim_api.staff_id, bot)


@pytest.fixture
def routing_rule(simulator_data, baseline, resource_registry):
    if simulator_data is None:
        return baseline("SIM_COLLAB_MATCH_CONFIG"), baseline("SIM_COLLAB_MATCH_VALUE")
    return simulator_data.routing_rule(resource_registry)


@pytest.fixture
def disabled_import_rule(
    simulator_data, baseline, request, resource_registry, sim_api, api
):
    if simulator_data is None:
        return baseline("SIM_DISABLED_IMPORT_RULE_ID")
    bot = request.getfixturevalue("golden_bot_path").rsplit("/", 1)[1]
    space = api(
        "POST", "/openapi/v1/bots/spaces/personal/initialize", body={"skipSC": True}
    )
    return simulator_data.disabled_rule(
        resource_registry, sim_api.staff_id, bot, space["space_id"]
    )


@pytest.fixture
def collaboration_context(
    simulator_data, baseline, request, resource_registry, sim_api, api
):
    if simulator_data is None:
        return baseline("SIM_COLLAB_CONTEXT_ID")
    bot = request.getfixturevalue("golden_bot_path").rsplit("/", 1)[1]
    space = api(
        "POST", "/openapi/v1/bots/spaces/personal/initialize", body={"skipSC": True}
    )
    objective = "Review fixture " + uuid.uuid4().hex
    verify_context = simulator_data.reserve_context(resource_registry, objective)
    data = api(
        "POST",
        "/openapi/v1/collaboration/task/context_collab",
        body={
            "space": {"space_id": str(space["space_id"]), "environment": "dev"},
            "principal_ref": {
                "principal_type": "human",
                "principal_id": sim_api.staff_id,
            },
            "method_kind": "Single",
            "executor_ref": {"agent_type": "bot", "agent_id": bot},
            "objective": objective,
        },
    )
    cid = data["collab_context_id"]
    verify_context(cid)
    return cid


@pytest.fixture(scope="session")
def governed_catalog(simulator_data, request):
    if simulator_data is not None:
        request.getfixturevalue("simulator_catalog")


@pytest.fixture(scope="session")
def initialization_skill(simulator_data, request):
    if simulator_data is not None:
        request.getfixturevalue("simulator_initialization")
