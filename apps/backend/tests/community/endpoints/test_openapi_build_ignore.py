"""Public writes exercise real principal verification, access, service and DB."""
import time
from secrets import token_hex
from types import SimpleNamespace

import jwt

from agentclaw.community.core.repository.protocols.build_ignore import BuildIgnoreRepositoryProtocol
from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
from agentclaw.community.utils.gateway_principal_config import init_principal_verifier_config
from tests.community.factories.build_ignore import BOT, ENTITY, OWNER, seed_build_ignore
from tests.community.framework import CaseInput, ExpectError, ExpectSuccess, endpoint_test

_KEY = token_hex(32)
_NOW = int(time.time())
_HEADERS = {"X-Avernet-Principal": jwt.encode({
    "iss": "gateway", "aud": "backend", "iat": _NOW, "exp": _NOW + 3600,
    "principals": [{"type": "user", "subject": {"id": OWNER, "username": "owner@example.test"}}],
}, _KEY, algorithm="HS256")}
_PATH = "/openapi/v1/bots/{bot_id}/build-ignore"
_RULE = "workflow/recovery/runtime.sqlite"


def _seed(world, *, paths=()):
    class PrincipalKeyResolver:
        def get_secret(self, _):
            return SimpleNamespace(secret_user="dummy", secret_value=_KEY)

    init_principal_verifier_config(PrincipalKeyResolver(), "test-key", strict=False)
    seed_build_ignore(world, paths=paths)


def _assert_persisted(response, world):
    config = world.get(BuildIgnoreRepositoryProtocol).get(
        env="dev", bot_id=BOT, entity_id=ENTITY, engine_type="openclaw",
    )
    data = response.json()["data"]
    assert data["entity_id"] == ENTITY
    assert (list(config.paths), config.revision) == (data["paths"], data["revision"])
    assert not world.get(DeviceAdapterTransport).calls_to("invoke")


def _assert_not_written(response, world):
    assert world.get(BuildIgnoreRepositoryProtocol).get(
        env="dev", bot_id=BOT, entity_id=ENTITY, engine_type="openclaw",
    ) is None


@endpoint_test(
    method="POST", path=_PATH, scenario="happy",
    input=CaseInput(headers=_HEADERS, query_params={"user_id": OWNER}, path_params={"bot_id": BOT},
                    json_body={"operation": "add", "path": _RULE}),
    seed=_seed, expect=ExpectSuccess(status=200, json_contains={
        "code": 200000, "data": {"scope": "build", "changed": True, "revision": 1, "paths": [_RULE]},
    }), extra_assertions=(_assert_persisted,),
)
def public_build_ignore_add():
    """Authorized writes reuse the original service without a runtime binding."""


@endpoint_test(
    method="POST", path=_PATH, scenario="remove",
    input=CaseInput(headers=_HEADERS, query_params={"user_id": OWNER}, path_params={"bot_id": BOT},
                    json_body={"operation": "remove", "path": _RULE}),
    seed=lambda world: _seed(world, paths=(_RULE,)), expect=ExpectSuccess(status=200, json_contains={
        "code": 200000, "data": {"changed": True, "revision": 2, "paths": []},
    }), extra_assertions=(_assert_persisted,),
)
def public_build_ignore_remove():
    """Removal changes the same real rule repository and revision."""


@endpoint_test(
    method="POST", path=_PATH, scenario="invalid_path",
    input=CaseInput(headers=_HEADERS, query_params={"user_id": OWNER}, path_params={"bot_id": BOT},
                    json_body={"operation": "add", "path": "../outside"}),
    seed=_seed, expect=ExpectError(status=409, json_contains={"code": 409000, "data": None,
                                                          "message": "invalid_ignore_path"}),
    extra_assertions=(_assert_not_written,),
)
def public_build_ignore_invalid_path():
    """The existing literal-path policy refuses an escape before persistence."""


@endpoint_test(
    method="POST", path=_PATH, scenario="required_path",
    input=CaseInput(headers=_HEADERS, query_params={"user_id": OWNER}, path_params={"bot_id": BOT},
                    json_body={"operation": "add", "path": "openclaw.json"}),
    seed=_seed, expect=ExpectError(status=409, json_contains={"code": 409000, "data": None,
                                                          "message": "required_build_path:openclaw.json"}),
    extra_assertions=(_assert_not_written,),
)
def public_build_ignore_required_path():
    """A required build file remains protected by the original domain service."""
