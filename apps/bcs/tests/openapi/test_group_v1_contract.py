import sys
from pathlib import Path

import yaml

BCS_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_ROOT = BCS_ROOT / "api-contracts" / "v1"
sys.path.insert(0, str(BCS_ROOT))

from scripts.bundle_openapi_contract import bundle_contract  # noqa: E402
from scripts.validate_openapi_contract import (  # noqa: E402
    INTERNAL_COLLABORATION_PREFIX,
    PUBLIC_COLLABORATION_PREFIX,
    _json_pointer,
    load_contract,
    validate_contract,
)

GROUPS_PATH = "/openapi/v1/collaboration/groups"
GROUP_PATH = "/openapi/v1/collaboration/groups/{group_id}"


def test_contract_obeys_bcn_openapi_rules() -> None:
    contract = load_contract(CONTRACT_ROOT)

    assert validate_contract(contract) == []


def test_contract_validator_keeps_public_and_internal_prefixes_separate() -> None:
    public_contract = load_contract(CONTRACT_ROOT)
    internal_contract = load_contract(CONTRACT_ROOT, entrypoint="internal.yaml")

    public_errors = validate_contract(
        public_contract, path_prefix=PUBLIC_COLLABORATION_PREFIX
    )
    assert public_errors == []
    assert (
        validate_contract(internal_contract, path_prefix=INTERNAL_COLLABORATION_PREFIX)
        == []
    )
    assert validate_contract(public_contract, path_prefix=INTERNAL_COLLABORATION_PREFIX)
    assert validate_contract(internal_contract, path_prefix=PUBLIC_COLLABORATION_PREFIX)


def test_group_contract_keeps_the_approved_compatibility_surface() -> None:
    contract = load_contract(CONTRACT_ROOT)
    serialized = repr(contract)

    assert "target_actor_id" in serialized
    assert "target_bot_uuid" not in serialized
    assert "bot_final_delivery" in serialized
    assert "sender_routes" not in serialized
    assert "routing_policy" not in serialized

    list_operation = contract["paths"][GROUPS_PATH]["get"]
    assert list_operation["operationId"] == "list_groups"
    query_names = {
        parameter["name"]
        for parameter in list_operation["parameters"]
        if parameter["in"] == "query"
    }
    assert query_names == {
        "view_bot_id",
        "offset",
        "limit",
        "q",
        "visibility",
        "membership",
        "kind",
        "strategy",
        "sort",
    }
    query_parameters = {
        parameter["name"]: parameter
        for parameter in list_operation["parameters"]
        if parameter["in"] == "query"
    }
    assert query_parameters["membership"]["schema"] == {
        "type": "string",
        "enum": ["direct", "session_only"],
        "default": "direct",
    }
    assert query_parameters["visibility"]["schema"] == {
        "type": "string",
        "enum": ["private", "public"],
    }
    assert query_parameters["sort"]["schema"] == {
        "type": "string",
        "enum": ["created_at", "last_activity"],
        "default": "created_at",
    }
    path_names = {
        parameter["name"]
        for parameter in list_operation["parameters"]
        if parameter["in"] == "path"
    }
    assert path_names == set()

    assert (
        contract["paths"][GROUPS_PATH]["post"]["responses"]["201"]["content"][
            "application/json"
        ]["schema"]["properties"]["code"]["const"]
        == 20_100
    )
    assert (
        contract["paths"][GROUP_PATH]["get"]["responses"]["200"][
            "content"
        ]["application/json"]["schema"]["properties"]["code"]["const"]
        == 20_000
    )
    assert set(
        contract["paths"][GROUPS_PATH]["post"]["responses"]["404"][
            "x-error-codes"
        ]
    ) == {"bot_not_found"}
    assert set(
        contract["paths"][GROUPS_PATH]["post"]["responses"]["409"][
            "x-error-codes"
        ]
    ) == {
        "conflict",
        "non_public_participant",
        "event_subscription_limit_reached",
        "eventing_disabled",
    }
    assert set(
        contract["paths"][GROUPS_PATH]["post"]["responses"]["400"][
            "x-error-codes"
        ]
    ) == {
        "invalid_request",
        "invalid_opening_message",
        "invalid_participant",
        "invalid_participant_binding",
        "invalid_event_filter",
        "invalid_webhook_url",
    }
    assert set(
        contract["paths"][GROUP_PATH]["get"]["responses"]["409"][
            "x-error-codes"
        ]
    ) == {"state_machine_definition_missing"}
    assert (
        contract["paths"][GROUP_PATH]["get"]["responses"]["400"][
            "x-error-codes"
        ]
        == ["invalid_request"]
    )
    assert set(
        contract["paths"][GROUP_PATH]["patch"]["responses"]["400"][
            "x-error-codes"
        ]
    ) == {
        "invalid_request",
        "invalid_opening_message",
        "group_a2a_id_unsupported",
    }
    assert set(
        contract["paths"][GROUP_PATH]["patch"]["responses"][
            "404"
        ]["x-error-codes"]
    ) == {"group_not_found", "bot_not_found"}
    assert set(
        contract["paths"][GROUP_PATH]["patch"]["responses"][
            "409"
        ]["x-error-codes"]
    ) == {
        "conflict",
        "non_public_participant",
        "state_machine_definition_missing",
    }
    assert (
        contract["paths"][GROUP_PATH]["delete"]["responses"][
            "400"
        ]["x-error-codes"]
        == ["invalid_request"]
    )


def test_group_opening_message_contract_is_normal_group_scoped_and_nullable() -> None:
    contract = load_contract(CONTRACT_ROOT)
    request_variants = contract["paths"][GROUPS_PATH]["post"]["requestBody"][
        "content"
    ]["application/json"]["schema"]["oneOf"]
    collaboration_request, dm_request = request_variants

    opening_create = collaboration_request["properties"]["opening_message"]
    assert opening_create["oneOf"][1] == {"type": "null"}
    assert "opening_message" not in dm_request["properties"]

    opening_patch = contract["paths"][GROUP_PATH]["patch"]["requestBody"][
        "content"
    ]["application/json"]["schema"]["properties"]["opening_message"]
    assert opening_patch["oneOf"][1] == {"type": "null"}

    detail_variants = contract["paths"][GROUP_PATH]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]["oneOf"]
    collaboration_detail, dm_detail = detail_variants
    assert "opening_message" in collaboration_detail["properties"]
    assert "opening_message" not in collaboration_detail["required"]
    assert "opening_message" not in dm_detail["properties"]

    opening_schema = collaboration_detail["properties"]["opening_message"]
    text_schema, aixui_schema = opening_schema["oneOf"]
    assert text_schema["maxLength"] == 65_536
    assert aixui_schema["additionalProperties"] is False
    assert set(aixui_schema["required"]) == {"type", "component"}
    assert aixui_schema["properties"]["type"]["enum"] == ["card", "panel"]
    assert (
        contract["paths"][GROUPS_PATH]["post"]["responses"]["200"]["content"][
            "application/json"
        ]["schema"]["properties"]["code"]["const"]
        == 20_000
    )


def test_group_create_response_exposes_optional_initial_manager_run() -> None:
    contract = load_contract(CONTRACT_ROOT)
    created = contract["paths"][GROUPS_PATH]["post"]["responses"]["201"]["content"][
        "application/json"
    ]["schema"]["properties"]["data"]
    collaboration_detail = created["oneOf"][0]
    assert collaboration_detail["properties"]["initial_session_id"]["type"] == "string"
    initial_run = collaboration_detail["properties"]["initial_run"]
    assert set(initial_run["required"]) == {
        "run_id",
        "bot_uuid",
        "activity_kind",
        "state",
        "started_at",
    }
    assert initial_run["properties"]["activity_kind"]["enum"] == ["group_bootstrap"]
    assert set(initial_run["properties"]["state"]["enum"]) == {"queued", "running", "failed"}


def test_group_create_inline_event_subscriptions_cannot_supply_scope() -> None:
    contract = load_contract(CONTRACT_ROOT)
    request_variants = contract["paths"][GROUPS_PATH]["post"]["requestBody"][
        "content"
    ]["application/json"]["schema"]["oneOf"]
    assert len(request_variants) == 2
    for request_variant in request_variants:
        subscriptions = request_variant["properties"]["event_subscriptions"]
        assert subscriptions["type"] == "array"
        inline = subscriptions["items"]
        assert inline["additionalProperties"] is False
        assert set(inline["required"]) == {"name", "event_filters", "sink"}
        assert "scope" not in inline["properties"]

    response_variants = contract["paths"][GROUPS_PATH]["post"]["responses"]["201"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]["oneOf"]
    assert len(response_variants) == 2
    for response_variant in response_variants:
        response_property = response_variant["properties"]["event_subscriptions"]
        assert response_property["type"] == "array"
        assert "event_subscriptions" not in response_variant["required"]


def test_group_detail_uses_human_or_owned_bot_resource_access() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][GROUP_PATH]["get"]

    assert "view_bot_id" not in {
        parameter["name"]
        for parameter in operation["parameters"]
        if parameter["in"] == "query"
    }
    forbidden = operation["responses"]["403"]
    assert forbidden["x-error-codes"] == ["forbidden"]
    description = forbidden["description"]
    assert "HumanOrOwnedBot Principal" in description
    # The current owning contract describes the session-based read relations
    # with this wording (the historical "participant relation" phrasing was
    # reworded when owner-mode reads moved onto session participation).
    assert "participation in any Session of this Group" in description
    assert "Bot management actor" in description


def test_contract_bundles_to_a_deterministic_document(
    tmp_path: Path,
) -> None:
    output = bundle_contract(CONTRACT_ROOT, tmp_path)
    first = output.read_text(encoding="utf-8")
    second = bundle_contract(CONTRACT_ROOT, tmp_path).read_text(encoding="utf-8")

    assert first == second
    assert "$ref:" not in first
    assert "operationId: list_groups" in first


def test_bundled_discriminator_mappings_resolve_inside_the_document(
    tmp_path: Path,
) -> None:
    output = bundle_contract(CONTRACT_ROOT, tmp_path)
    contract = yaml.safe_load(output.read_text(encoding="utf-8"))

    def visit(value: object) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if not isinstance(value, dict):
            return
        discriminator = value.get("discriminator")
        if isinstance(discriminator, dict):
            for target in discriminator.get("mapping", {}).values():
                assert target.startswith("#/")
                _json_pointer(contract, target[1:])
        for item in value.values():
            visit(item)

    visit(contract)


def test_add_group_participant_accepts_actor_id_and_optional_scope() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][
        "/openapi/v1/collaboration/groups/{group_id}/participants"
    ]["post"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]

    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["actor_id"]
    assert set(schema["properties"]) == {"actor_id", "message_view_scope"}
    assert schema["properties"]["actor_id"] == {"type": "string"}
    assert schema["properties"]["message_view_scope"]["enum"] == [
        "full",
        "participant",
    ]


def test_update_group_participant_accepts_mode_or_scope() -> None:
    contract = load_contract(CONTRACT_ROOT)
    path_item = contract["paths"][
        "/openapi/v1/collaboration/groups/{group_id}/participants/{actor_id}"
    ]

    assert "patch" in path_item
    assert "delete" in path_item
    operation = path_item["patch"]
    assert operation["operationId"] == "update_group_participant"
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert schema["minProperties"] == 1
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"mode", "message_view_scope"}
    assert schema["properties"]["message_view_scope"]["enum"] == [
        "full",
        "participant",
    ]


def test_list_groups_uses_the_shared_view_actor_query() -> None:
    contract = load_contract(CONTRACT_ROOT)
    path = "/openapi/v1/collaboration/groups"

    assert "/openapi/v1/collaboration/bots/{bot_id}/groups" not in contract["paths"]
    operation = contract["paths"][path]["get"]
    assert operation["operationId"] == "list_groups"
    path_names = {
        parameter["name"]
        for parameter in operation["parameters"]
        if parameter["in"] == "path"
    }
    query_names = {
        parameter["name"]
        for parameter in operation["parameters"]
        if parameter["in"] == "query"
    }

    assert path_names == set()
    assert query_names == {
        "view_bot_id",
        "offset",
        "limit",
        "q",
        "visibility",
        "membership",
        "kind",
        "strategy",
        "sort",
    }
    assert "post" in contract["paths"][path]


def test_delete_group_accepts_optional_acting_bot_id_query() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][GROUP_PATH]["delete"]
    queries = {
        parameter["name"]: parameter
        for parameter in operation["parameters"]
        if parameter["in"] == "query"
    }

    assert queries == {
        "acting_bot_id": {
            "name": "acting_bot_id",
            "in": "query",
            "required": False,
            "description": "Optional Bot identity perspective for the delete decision. A Human caller may select an owned Bot; a Bot caller may select only itself. Omit to use the selected HumanOrOwnedBot Principal.",
            "schema": {"type": "string", "minLength": 1},
        }
    }


def test_group_detail_and_mutations_use_human_or_owned_bot() -> None:
    contract = load_contract(CONTRACT_ROOT)

    for method in ("get", "patch", "delete"):
        operation = contract["paths"][GROUP_PATH][method]
        assert operation["x-avernet-security"] == {
            "user": "optional",
            "app": "required",
            "bot": "optional",
        }
        assert operation["x-bcn-identity-policy"] == "human_or_owned_bot"


def test_create_group_request_defaults_private_visibility_and_chat_delivery() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][GROUPS_PATH]["post"]
    assert operation["x-avernet-security"] == {
        "user": "optional",
        "app": "required",
        "bot": "optional",
    }
    assert operation["x-bcn-identity-policy"] == "human_or_owned_bot"
    request_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    create_group_schema = next(
        schema
        for schema in request_schema["oneOf"]
        if schema["properties"]["group_kind"]["const"] == "normal"
    )

    assert "visibility" not in create_group_schema["properties"]
    chat_config = next(
        schema
        for schema in create_group_schema["properties"]["collaboration"]["oneOf"]
        if schema["properties"]["strategy"]["const"] == "chat"
    )
    assert chat_config["required"] == ["strategy"]
    assert chat_config["properties"]["delivery_policy"]["default"] == {
        "bot_final_delivery": "send_to_driver"
    }
    delivery_policy = chat_config["properties"]["delivery_policy"]
    assert delivery_policy["required"] == ["bot_final_delivery"]
    assert delivery_policy["properties"]["bot_final_delivery"]["default"] == "send_to_driver"


def test_create_state_machine_group_accepts_definition_content_yaml() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][GROUPS_PATH]["post"]
    request_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    create_group_schema = next(
        schema
        for schema in request_schema["oneOf"]
        if schema["properties"]["group_kind"]["const"] == "normal"
    )
    state_machine_config = next(
        schema
        for schema in create_group_schema["properties"]["collaboration"]["oneOf"]
        if schema["properties"]["strategy"]["const"] == "state_machine"
    )
    definition = state_machine_config["properties"]["definition"]

    assert definition == {
        "type": "object",
        "additionalProperties": False,
        "required": ["content_yaml"],
        "properties": {"content_yaml": {"type": "string", "minLength": 1}},
    }
    assert "definition_id" not in repr(state_machine_config)
    assert "version" not in definition["properties"]


def test_update_group_accepts_only_the_current_patch_fields() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][GROUP_PATH]["patch"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]

    assert schema["additionalProperties"] is False
    assert schema["minProperties"] == 1
    assert schema["properties"]["context"] == {"type": "string"}
    # `catalog_labels` joined the PATCH field set with the configured
    # catalog-labels plan; `supportA2A` is the group A2A switch (spec §3).
    assert set(schema["properties"]) == {
        "name", "context", "opening_message", "visibility", "delivery_policy",
        "human_mention_notify_mode", "catalog_labels", "supportA2A",
    }


def test_update_group_notify_mode_is_omitted_but_non_null() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][GROUP_PATH]["patch"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]

    assert schema["minProperties"] == 1
    assert schema["additionalProperties"] is False
    # The field is optional in the request body, but an explicit null is
    # rejected at the HTTP boundary: the schema must not admit nulls.
    notify_mode = schema["properties"]["human_mention_notify_mode"]
    assert notify_mode["enum"] == ["driver_bot_only", "all", "none"]
    assert notify_mode["type"] == "string"
    assert "oneOf" not in notify_mode


NOTIFY_MODE_ENUM = ["driver_bot_only", "all", "none"]


def test_create_group_notify_mode_is_optional_non_null_and_normal_only() -> None:
    contract = load_contract(CONTRACT_ROOT)
    variants = contract["paths"][GROUPS_PATH]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]["oneOf"]
    normal, dm = variants
    field = normal["properties"]["human_mention_notify_mode"]
    assert field["enum"] == NOTIFY_MODE_ENUM
    assert field["type"] == "string"
    assert field["default"] == "all"
    assert "human_mention_notify_mode" not in normal["required"]
    assert "human_mention_notify_mode" not in dm["properties"]


def test_group_notify_mode_is_required_on_every_response_shape() -> None:
    contract = load_contract(CONTRACT_ROOT)

    detail_variants = contract["paths"][GROUP_PATH]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]["oneOf"]
    collaboration_detail, dm_detail = detail_variants
    summary_items = contract["paths"][GROUPS_PATH]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]["properties"]["items"]["items"]
    normal_summary, dm_summary = summary_items["oneOf"]

    for shape in (collaboration_detail, dm_detail, normal_summary, dm_summary):
        assert "human_mention_notify_mode" in shape["required"]
        assert shape["additionalProperties"] is False
        assert shape["properties"]["human_mention_notify_mode"]["type"] == "string"
        assert shape["properties"]["human_mention_notify_mode"]["enum"] == NOTIFY_MODE_ENUM

    # The reusable schema keeps the shared three-value enum definition.
    create_detail = contract["paths"][GROUPS_PATH]["post"]["responses"]["201"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]["oneOf"][0]
    assert (
        create_detail["properties"]["human_mention_notify_mode"]["enum"]
        == NOTIFY_MODE_ENUM
    )


PUBLIC_GROUPS_PATH = "/openapi/v1/collaboration/public-groups"


def test_list_public_groups_endpoint_exists() -> None:
    contract = load_contract(CONTRACT_ROOT)
    operation = contract["paths"][PUBLIC_GROUPS_PATH]["get"]

    assert operation["operationId"] == "list_public_groups"
    query_names = {
        parameter["name"]
        for parameter in operation["parameters"]
        if parameter["in"] == "query"
    }
    assert query_names == {"offset", "limit", "q", "strategy"}
    assert operation["x-avernet-security"] == {"user": "required"}
    # load_contract 会递归解析并内联所有 $ref（validate_openapi_contract.py:68-99），
    # 解析后 200 响应 schema 是完整的 GroupPageEnvelope 对象，无 "$ref" 键。
    # 按解析后的形状断言，仿既有测试风格。
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema["properties"]["code"]["const"] == 20_000
    assert "items" in schema["properties"]["data"]["properties"]


def test_public_groups_path_does_not_collide_with_group_id_path() -> None:
    contract = load_contract(CONTRACT_ROOT)

    # The plaza catalog lives at a distinct top-level path so the
    # {group_id} parameter on /groups/{group_id} cannot shadow it.
    assert PUBLIC_GROUPS_PATH in contract["paths"]
    assert "/openapi/v1/collaboration/groups/public" not in contract["paths"]


def test_group_support_a2_a_is_omittable_but_never_null() -> None:
    contract = load_contract(CONTRACT_ROOT)

    update = contract["paths"][GROUP_PATH]["patch"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    patch_field = update["properties"]["supportA2A"]
    assert patch_field["type"] == "boolean"
    assert "oneOf" not in patch_field
    assert "supportA2A" not in update.get("required", [])

    create_variants = contract["paths"][GROUPS_PATH]["post"]["requestBody"][
        "content"
    ]["application/json"]["schema"]["oneOf"]
    normal, dm = create_variants
    create_field = normal["properties"]["supportA2A"]
    assert create_field["type"] == "boolean"
    assert "oneOf" not in create_field
    assert "supportA2A" not in normal["required"]
    # A DM create does not accept the field: DM Groups are never A2A Agents.
    assert "supportA2A" not in dm["properties"]


def test_group_support_a2_a_is_required_on_the_normal_detail_variant() -> None:
    contract = load_contract(CONTRACT_ROOT)

    detail_variants = contract["paths"][GROUP_PATH]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]["oneOf"]
    collaboration_detail, dm_detail = detail_variants
    assert "supportA2A" in collaboration_detail["required"]
    assert collaboration_detail["properties"]["supportA2A"]["type"] == "boolean"
    # The switch is a normal-collaboration property; DM details do not carry it.
    assert "supportA2A" not in dm_detail["properties"]

    create_detail = contract["paths"][GROUPS_PATH]["post"]["responses"]["201"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]["oneOf"][0]
    assert create_detail["properties"]["supportA2A"]["type"] == "boolean"
    assert "supportA2A" in create_detail["required"]


def test_standalone_a2_a_withdrawal_returns_a_receipt_variant() -> None:
    contract = load_contract(CONTRACT_ROOT)
    patch_response = contract["paths"][GROUP_PATH]["patch"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]["properties"]["data"]

    one_of = patch_response["oneOf"]
    assert len(one_of) == 3
    collaboration_detail, dm_detail, receipt = one_of
    assert collaboration_detail["properties"]["kind"]["const"] == "normal"
    assert dm_detail["properties"]["kind"]["const"] == "dm"
    assert set(receipt["required"]) == {
        "group_id",
        "version",
        "visibility",
        "supportA2A",
    }
    assert receipt["additionalProperties"] is False
    assert receipt["properties"]["supportA2A"]["const"] is False
    assert receipt["properties"]["version"]["type"] == "integer"
    # Only the withdrawal returns the receipt: every other successful patch
    # keeps the ordinary detail, and `kind` stays required on both detail
    # variants to keep the union disjoint.
    assert "kind" in collaboration_detail["required"]
    assert "kind" in dm_detail["required"]
