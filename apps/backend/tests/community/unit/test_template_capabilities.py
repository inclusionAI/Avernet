from agentclaw.community.core.bot_management.capabilities import (
    can_create_service_with_template,
    can_join_bcn_as_provider,
    can_upgrade_to_service_bot,
    has_declared_capabilities,
    is_native_service_bot_template,
    is_template_factory_config,
)


def test_declared_capabilities_empty_dict_still_takes_over():
    template_config = {"capabilities": {}}

    assert has_declared_capabilities(template_config) is True
    assert can_join_bcn_as_provider(template_config) is False


def test_can_join_bcn_as_provider_reads_nested_flag():
    template_config = {"capabilities": {"bcn": {"join_as_provider": True}}}

    assert can_join_bcn_as_provider(template_config) is True


def test_missing_or_invalid_capabilities_default_false():
    assert has_declared_capabilities(None) is False
    assert can_join_bcn_as_provider(None) is False
    assert can_join_bcn_as_provider({"capabilities": None}) is False
    assert can_join_bcn_as_provider({"capabilities": {"bcn": None}}) is False


def test_can_join_bcn_as_provider_reads_flat_available_tc_flag():
    template_config = {"capabilities": {"enable_bcn_network": True}}

    assert can_join_bcn_as_provider(template_config) is True


def test_flat_false_takes_over_legacy_shape():
    template_config = {
        "capabilities": {
            "enable_bcn_network": False,
            "bcn": {"join_as_provider": True},
        }
    }

    assert can_join_bcn_as_provider(template_config) is False


def test_template_factory_config_marker_detection():
    assert is_template_factory_config({"template_key": "normalCC"}) is True
    assert is_template_factory_config({"template_uid": "aicoding"}) is True
    assert is_template_factory_config({"capabilities": {}}) is False


def test_can_join_bcn_as_provider_reads_legacy_nested_bool():
    template_config = {"capabilities": {"bcn": True}}

    assert can_join_bcn_as_provider(template_config) is True


def test_can_upgrade_to_service_bot_reads_flat_and_nested_flags():
    assert can_upgrade_to_service_bot({"capabilities": {"upgrade_service_bot": True}}) is True
    assert can_upgrade_to_service_bot({"capabilities": {"upgrade_service_bot": False}}) is False
    assert (
        can_upgrade_to_service_bot(
            {"capabilities": {"upgrade_to_service": {"allowed": True}}}
        )
        is True
    )
    assert can_upgrade_to_service_bot(None) is False


def test_application_coding_is_native_service_bot_template():
    assert is_native_service_bot_template("applicationCoding") is True
    assert is_native_service_bot_template("personalCoding") is False
    assert is_native_service_bot_template("architect") is False


def test_application_coding_allows_service_create_without_capabilities():
    assert can_create_service_with_template("applicationCoding", None) is True
    assert can_create_service_with_template("applicationCoding", {"capabilities": {}}) is True


def test_foreign_template_service_create_requires_declared_capability():
    assert (
        can_create_service_with_template(
            "architect", {"capabilities": {"upgrade_service_bot": True}}
        )
        is True
    )
    assert (
        can_create_service_with_template(
            "architect", {"capabilities": {"bcn": {"join_as_provider": True}}}
        )
        is True
    )
    assert can_create_service_with_template("architect", {"capabilities": {}}) is False
