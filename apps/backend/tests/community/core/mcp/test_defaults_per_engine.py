from agentclaw.community.core.mcp.services._defaults import (
    _UCT_SERVER_CODE,
    get_default_cli_items,
    get_default_mcp_server_codes,
    get_default_mcp_servers,
)


BCS_MCP_SERVER_CODE = "mcp.ant.agentclawscs.bcs_mcp"
ECB_KNOWLEDGE_MCP_SERVER_CODE = "mcp.ant.ecb.ecb-knowledge-mcp-service"


def test_openclaw_defaults_preserved():
    servers = get_default_mcp_servers("openclaw")
    codes = [s["server_code"] for s in servers]
    assert "mcp.ant.antprocessai.anttaskmcp" in codes
    assert "mcp.ant.antdingopenapi.antdingtodomcpserver" in codes
    assert BCS_MCP_SERVER_CODE in codes
    assert "hitl" in codes


def test_claude_code_has_its_own_list():
    servers = get_default_mcp_servers("claude-code")
    assert isinstance(servers, list)


CLAUDE_CODE_REQUIRED_DEFAULT_MCPS = (
    "mcp.ant.archassistant-mcp.appmcp",
    "mcp.ant.antcodemcp.code.mcpserver",
    "mcp.ant.rgmcpserver.rgfastcheckmcpserver",
    "mcp.ant.faas.skylarkmcpserver.skylarkmcpserver",
)


def test_claude_code_includes_required_coding_mcps_exactly_once():
    codes = get_default_mcp_server_codes("claude_code")
    for code in CLAUDE_CODE_REQUIRED_DEFAULT_MCPS:
        assert codes.count(code) == 1, f"expected exactly one claude_code default MCP: {code}"


def test_claude_code_merges_aicoding_research_mcps():
    servers = get_default_mcp_servers("claude_code")
    codes = [s["server_code"] for s in servers]
    # claude_code 原有 12 项全部保留（不丢能力）。
    assert "mcp.ant.antcodemcp.code.mcpserver" in codes
    assert "mcp.ant.brwithub.worksummaryserver" in codes
    assert "mcp.ant.homistudio.meetmcp" in codes
    # aicoding 独有的 7 个研发 MCP 已补入（不重复添加，不靠 template_type 判定）。
    aicoding_only = (
        "mcp.ant.zlatan.yuntumcpserver",
        "mcp.ant.alipaybase-antlogsmcp.mcp-server",
        "mcp.ant.arkai.assistantmcpserver",
        "mcp.ant.faas.aixjiter.AixCodingMemoryMCP",
        "mcp.ant.faas.aixjiter.CodeUserMCP",
        "mcp.ant.faas.aixjiter.AixArchBotMCP",
        "mcp.ant.rgmcpserver.rgfastcheckmcpserver",
    )
    for code in aicoding_only:
        assert code in codes, f"missing aicoding-only MCP in claude_code: {code}"
    # 无重复。
    assert len(codes) == len(set(codes))
    # 12 原有 + 7 研发 MCP + 1 应用信息 MCP + 1 clawmind + 1 ECB 知识库 MCP = 22。
    assert len(codes) == 22


def test_aicoding_has_its_own_list():
    servers = get_default_mcp_servers("aicoding")
    codes = [s["server_code"] for s in servers]
    assert isinstance(servers, list)
    assert len(servers) == 24
    assert "mcp.ant.arkai.assistantmcpserver" in codes
    assert "mcp.ant.arkai.dimamcpserver" in codes
    assert "mcp.ant.faas.aixjiter.AixCodingMemoryMCP" in codes
    assert "mcp.ant.faas.aixjiter.CodeUserMCP" in codes
    assert "mcp.ant.rgmcpserver.rgfastcheckmcpserver" in codes
    assert "mcp.ant.antcodemcp.code.mcpserver" in codes
    assert "mcp.ant.antprocessai.anttaskmcp" in codes
    assert "mcp.ant.faas.apicapture.apicapture" in codes
    assert "mcp.ant.observmcp.antmonitor" in codes
    assert BCS_MCP_SERVER_CODE in codes
    assert "hitl" in codes
    assert "clawmind" in codes
    # Removed legacy server must no longer be in the aicoding defaults.
    assert "mcp.ant.secaibase.secknowledgemcpserver" not in codes
    # No duplicate entries (dimamcpserver was previously listed twice).
    assert len(codes) == len(set(codes))
    # Different list object from openclaw — no accidental sharing.
    assert servers is not get_default_mcp_servers("openclaw")


def test_hitl_is_default_for_mcp_enabled_engines():
    assert "hitl" in get_default_mcp_server_codes("openclaw")
    assert "hitl" in get_default_mcp_server_codes("claude_code")
    assert "hitl" in get_default_mcp_server_codes("hermes")
    assert "hitl" in get_default_mcp_server_codes("aicoding")
    assert "hitl" not in get_default_mcp_server_codes("moltis")


def test_clawmind_is_default_for_coding_engines():
    assert "clawmind" in get_default_mcp_server_codes("claude_code")
    assert "clawmind" in get_default_mcp_server_codes("aicoding")
    assert "clawmind" not in get_default_mcp_server_codes("openclaw")
    assert "clawmind" not in get_default_mcp_server_codes("hermes")


def test_bcs_mcp_is_default_for_mcp_enabled_engines():
    assert BCS_MCP_SERVER_CODE in get_default_mcp_server_codes("openclaw")
    assert BCS_MCP_SERVER_CODE in get_default_mcp_server_codes("claude_code")
    assert BCS_MCP_SERVER_CODE in get_default_mcp_server_codes("hermes")
    assert BCS_MCP_SERVER_CODE in get_default_mcp_server_codes("aicoding")
    assert BCS_MCP_SERVER_CODE not in get_default_mcp_server_codes("moltis")


def test_ecb_knowledge_mcp_is_default_for_mcp_enabled_engines():
    for engine in ("openclaw", "teclaw", "claude_code", "hermes", "aicoding"):
        assert ECB_KNOWLEDGE_MCP_SERVER_CODE in get_default_mcp_server_codes(engine)
    assert ECB_KNOWLEDGE_MCP_SERVER_CODE not in get_default_mcp_server_codes("moltis")


def test_ecb_knowledge_mcp_default_carries_display_name():
    """Every engine's default entry must carry a real display name.

    The Bot MCP list synthesises an entry for a default code that has no
    ``ac_skill_set_mcp`` row and falls back to ``server_code.split(".")[-1]``
    when the default config has no ``name`` — which surfaced
    ``ecb-knowledge-mcp-service`` in the frontend instead of the Chinese label.
    """
    for engine in ("openclaw", "teclaw", "claude_code", "hermes", "aicoding"):
        entry = next(
            server
            for server in get_default_mcp_servers(engine)
            if server["server_code"] == ECB_KNOWLEDGE_MCP_SERVER_CODE
        )
        assert entry.get("name") == "TeamClaw知识库MCP", engine
        assert entry.get("description"), engine


def test_unknown_engine_returns_empty():
    assert get_default_mcp_servers("does-not-exist") == []


def test_codes_helper_uses_engine():
    openclaw_codes = get_default_mcp_server_codes("openclaw")
    claude_codes = get_default_mcp_server_codes("claude-code")
    assert openclaw_codes != claude_codes or openclaw_codes == [] == claude_codes
    aicoding_codes = get_default_mcp_server_codes("aicoding")
    assert openclaw_codes != aicoding_codes
    assert all(isinstance(c, str) for c in openclaw_codes)


def test_default_engine_fallback():
    # Calling without engine_type must not crash; it returns the DEFAULT_ENGINE_TYPE list.
    assert get_default_mcp_servers() == get_default_mcp_servers("openclaw")
    assert get_default_mcp_server_codes() == get_default_mcp_server_codes("openclaw")


def _uct_entry(servers):
    return next(s for s in servers if s["server_code"] == _UCT_SERVER_CODE)


def test_uct_is_a_header_free_default_for_supported_engines():
    for engine in ("openclaw", "claude_code", "hermes", "aicoding"):
        assert "headers" not in _uct_entry(get_default_mcp_servers(engine))


def test_uct_is_not_a_default_for_other_engines():
    for engine in ("teclaw", "moltis"):
        assert _UCT_SERVER_CODE not in get_default_mcp_server_codes(engine)



# ── 默认 CLI 列表（aicoding 链路：aicoding 引擎 / claude_code 研发模板）──

_EXPECTED_CLI_CODES = (
    "adev-cli", "acli", "antcode-cli", "linke-cli",
    "linkw-cli", "qmx-invoke-cli", "serverless", "derisk-cli",
    "yuque-cli", "aixdev-cli",
    "fastcheck-cli", "antcode", "dima-cli", "skybase", "fab-knowledge",
)


def _assert_default_clis(items):
    codes = [it["cli_code"] for it in items]
    assert len(items) == len(_EXPECTED_CLI_CODES)
    for code in _EXPECTED_CLI_CODES:
        assert code in codes
    for it in items:
        assert "cli_code" in it
        assert "cli_name" in it
        assert "cli_desc" in it
    assert len(codes) == len(set(codes))


def test_aicoding_engine_has_default_cli_items():
    items = get_default_cli_items("aicoding")
    _assert_default_clis(items)


def test_claude_code_personal_coding_uses_aicoding_link():
    items = get_default_cli_items("claude_code", "personalCoding")
    _assert_default_clis(items)


def test_claude_code_application_coding_uses_aicoding_link():
    items = get_default_cli_items("claude_code", "applicationCoding")
    _assert_default_clis(items)


def test_claude_code_non_normal_template_uses_aicoding_link():
    for template_type in ("personalCoding", "applicationCoding", "generalCC", "service", "other"):
        items = get_default_cli_items("claude_code", template_type)
        _assert_default_clis(items)


def test_claude_code_without_template_or_normal_template_returns_empty():
    # claude_code 不带 template_type → 不走 aicoding 链路（返回空）
    assert get_default_cli_items("claude_code") == []
    # 与 BaaS 分桶规则一致：normalCC 不走 aicoding 默认能力桶。
    assert get_default_cli_items("claude_code", "normalCC") == []
    # 非字符串且不可哈希的 template_type（来自用户 JSON）→ 不抛 TypeError，空（fail-closed）
    assert get_default_cli_items("claude_code", []) == []
    assert get_default_cli_items("claude_code", {}) == []
    # aicoding 引擎不依赖 template_type，始终返回默认 CLI 项
    assert len(get_default_cli_items("aicoding", [])) == len(_EXPECTED_CLI_CODES)


def test_non_aicoding_engines_return_empty_regardless_of_template():
    for engine in ("openclaw", "hermes", "moltis"):
        assert get_default_cli_items(engine) == []
        assert get_default_cli_items(engine, "personalCoding") == []
        assert get_default_cli_items(engine, "applicationCoding") == []


def test_default_cli_items_none_engine_returns_empty():
    assert get_default_cli_items(None) == []
    assert get_default_cli_items(None, "personalCoding") == []
    assert get_default_cli_items("") == []


def test_yuque_cli_is_default_entry():
    """yuque-cli keeps its full shape and flows through the shared aicoding link."""
    items = get_default_cli_items("aicoding")
    yuque = [it for it in items if it["cli_code"] == "yuque-cli"]
    assert len(yuque) == 1
    assert yuque[0] == {
        "cli_code": "yuque-cli",
        "cli_name": "yuque-cli",
        "cli_desc": "yuque cli",
    }
    codes = [it["cli_code"] for it in items]
    assert len(codes) == len(set(codes))
    # the claude_code coding templates share the same aicoding link, so the
    # entry flows through that path too.
    codes_cc = [it["cli_code"] for it in get_default_cli_items("claude_code", "applicationCoding")]
    assert "yuque-cli" in codes_cc


def test_aixdev_cli_is_default_entry():
    """aixdev-cli keeps its full shape and flows through the shared aicoding link."""
    items = get_default_cli_items("aicoding")
    aixdev = [it for it in items if it["cli_code"] == "aixdev-cli"]
    assert len(aixdev) == 1
    assert aixdev[0] == {
        "cli_code": "aixdev-cli",
        "cli_name": "aixdev-cli",
        "cli_desc": "Aix 研发能力管理命令行工具",
    }
    codes = [it["cli_code"] for it in items]
    assert len(codes) == len(set(codes))
    # the claude_code coding templates share the same aicoding link, so the
    # entry flows through that path too.
    codes_cc = [it["cli_code"] for it in get_default_cli_items("claude_code", "applicationCoding")]
    assert "aixdev-cli" in codes_cc


MASA_UI_TEST_DEFAULT_MCP_CODES = (
    "mcp.ant.faas.apicapture.apicapture",
    "mcp.ant.observmcp.antmonitor",
)
MASA_UI_TEST_DEFAULT_CLI_CODES = (
    "fastcheck-cli", "antcode", "dima-cli", "skybase", "fab-knowledge",
)


def test_aicoding_includes_masa_ui_test_mcp_defaults():
    """MASA UI test dependencies are default only for the aicoding bucket."""
    servers = get_default_mcp_servers("aicoding")
    by_code = {s["server_code"]: s for s in servers}
    names = {
        "mcp.ant.faas.apicapture.apicapture": "OneAPI 开放服务MCP",
        "mcp.ant.observmcp.antmonitor": "蚂蚁可观测MCP（Antmonitor）",
    }
    for code in MASA_UI_TEST_DEFAULT_MCP_CODES:
        assert code in by_code
        assert by_code[code].get("name") == names[code]
        assert by_code[code].get("description")
    for engine in ("openclaw", "teclaw", "claude_code", "hermes", "moltis"):
        engine_codes = get_default_mcp_server_codes(engine)
        for code in MASA_UI_TEST_DEFAULT_MCP_CODES:
            assert code not in engine_codes, f"{code} leaked into {engine} defaults"


def test_aicoding_appends_masa_ui_test_cli_defaults():
    """The MASA UI test CLIs are appended after the existing roster."""
    items = get_default_cli_items("aicoding")
    codes = [it["cli_code"] for it in items]
    assert tuple(codes[-len(MASA_UI_TEST_DEFAULT_CLI_CODES):]) == MASA_UI_TEST_DEFAULT_CLI_CODES
    for code in MASA_UI_TEST_DEFAULT_CLI_CODES:
        entry = next(it for it in items if it["cli_code"] == code)
        assert entry["cli_name"] == code
        assert entry["cli_desc"]
    codes_cc = [
        it["cli_code"]
        for it in get_default_cli_items("claude_code", "applicationCoding")
    ]
    for code in MASA_UI_TEST_DEFAULT_CLI_CODES:
        assert code in codes_cc


def test_default_cli_items_returns_copy():
    items = get_default_cli_items("aicoding")
    items[0]["cli_code"] = "mutated"
    # 再次取不应被污染
    assert get_default_cli_items("aicoding")[0]["cli_code"] == "adev-cli"
    # claude_code 研发模板同样返还副本
    items2 = get_default_cli_items("claude_code", "personalCoding")
    items2[0]["cli_code"] = "mutated"
    assert get_default_cli_items("claude_code", "personalCoding")[0]["cli_code"] == "adev-cli"


def test_template_config_mcps_append_and_override_defaults():
    template_config = {
        "bot_template_config": {
            "preset_capabilities": {
                "mcp": [
                    {
                        "server_code": "mcp.ant.arkai.dimamcpserver",
                        "name": "Template Dima",
                        "description": "template override",
                    },
                    {
                        "server_code": "mcp.ant.custom.template.server",
                        "name": "Template Custom",
                        "description": "template appended",
                    },
                ]
            }
        }
    }

    ext_info = {"template_config": template_config}
    servers = get_default_mcp_servers("aicoding", ext_info=ext_info)
    codes = [s["server_code"] for s in servers]

    assert codes.count("mcp.ant.arkai.dimamcpserver") == 1
    assert "mcp.ant.custom.template.server" in codes
    overridden = next(s for s in servers if s["server_code"] == "mcp.ant.arkai.dimamcpserver")
    assert overridden["name"] == "Template Dima"
    assert overridden["description"] == "template override"
    appended = next(s for s in servers if s["server_code"] == "mcp.ant.custom.template.server")
    assert appended["name"] == "Template Custom"


def test_resolved_template_config_mcps_append_defaults():
    template_config = {
        "template_key": "mcptest",
        "bot_template_config": {
            "preset_capabilities": {
                "mcp": [
                    {
                        "server_code": "mcp.ant.agentix.112858.baishitong",
                        "name": "Aix 安全百事通",
                        "description": "Aix 安全百事通",
                    },
                    {
                        "server_code": "mcp.ant.productai.product-query-tool",
                        "name": "找产品、找人、找服务、找文档",
                        "description": "产品星球提供的：找产品、找人、找服务、找文档(语雀)、语雀文档URL解析等。",
                    },
                ]
            }
        },
    }

    codes = get_default_mcp_server_codes(
        "aicoding",
        ext_info={"template_config": template_config},
    )

    assert "mcp.ant.agentix.112858.baishitong" in codes
    assert "mcp.ant.productai.product-query-tool" in codes


def test_template_config_top_level_mcp_presets_are_ignored():
    template_config = {
        "preset_capabilities": {
            "mcp": [
                {
                    "server_code": "mcp.ant.custom.template.server",
                    "name": "Template Custom",
                }
            ]
        }
    }

    assert "mcp.ant.custom.template.server" not in get_default_mcp_server_codes(
        "aicoding", ext_info={"template_config": template_config}
    )


def test_legacy_wrapped_template_config_mcp_presets_are_ignored():
    template_config = {
        "template_config": {
            "preset_capabilities": {
                "mcp": [
                    {
                        "server_code": "mcp.ant.custom.template.server",
                        "name": "Template Custom",
                    }
                ]
            }
        }
    }

    assert "mcp.ant.custom.template.server" not in get_default_mcp_server_codes(
        "aicoding", ext_info={"template_config": template_config}
    )


def test_template_config_mcp_presets_are_aicoding_specific():
    template_config = {
        "bot_template_config": {
            "preset_capabilities": {
                "mcp": [
                    {
                        "server_code": "mcp.ant.custom.template.server",
                        "name": "Template Custom",
                        "description": "template appended",
                    }
                ]
            }
        }
    }

    assert "mcp.ant.custom.template.server" in get_default_mcp_server_codes(
        "aicoding", ext_info={"template_config": template_config}
    )
    assert "mcp.ant.custom.template.server" not in get_default_mcp_server_codes(
        "claude_code", ext_info={"template_config": template_config}
    )
    assert "mcp.ant.custom.template.server" not in get_default_mcp_server_codes(
        "openclaw", ext_info={"template_config": template_config}
    )


def test_claude_code_coding_template_uses_aicoding_mcp_bucket():
    template_config = {
        "bot_template_config": {
            "preset_capabilities": {
                "mcp": [
                    {
                        "server_code": "mcp.ant.custom.template.server",
                        "name": "Template Custom",
                    }
                ]
            }
        }
    }
    ext_info = {"template_config": template_config}

    codes = get_default_mcp_server_codes(
        "claude_code",
        "personalCoding",
        ext_info=ext_info,
    )

    assert "mcp.ant.antcodemcp.code.mcpserver" in codes
    assert "mcp.ant.custom.template.server" in codes
    assert "clawmind" in codes


def test_claude_code_template_factory_non_normal_uses_aicoding_mcp_bucket():
    template_config = {
        "bot_template_config": {
            "preset_capabilities": {
                "mcp": [
                    {
                        "server_code": "mcp.ant.custom.template.server",
                        "name": "Template Custom",
                    }
                ]
            }
        }
    }
    ext_info = {"template_config": template_config}

    codes = get_default_mcp_server_codes(
        "claude_code",
        "generalCC",
        ext_info=ext_info,
    )

    assert "mcp.ant.antcodemcp.code.mcpserver" in codes
    assert "mcp.ant.custom.template.server" in codes
    assert "clawmind" in codes


def test_claude_code_normal_template_keeps_claude_mcp_bucket():
    codes = get_default_mcp_server_codes(
        "claude_code",
        template_type="normalCC",
    )

    assert "clawmind" in codes
    assert "mcp.ant.agentix.112858.aixAicoding" not in codes


def test_template_config_clis_append_and_override_defaults():
    template_config = {
        "bot_template_config": {
            "preset_capabilities": {
                "cli": [
                    {
                        "cli_code": "antcode-cli",
                        "cli_name": "Template AntCode",
                        "cli_desc": "template override",
                    },
                    {
                        "cli_code": "custom-cli",
                        "cli_name": "Custom CLI",
                        "cli_desc": "template appended",
                    },
                ]
            }
        }
    }

    items = get_default_cli_items(
        "aicoding",
        ext_info={"template_config": template_config},
    )
    codes = [it["cli_code"] for it in items]

    assert codes.count("antcode-cli") == 1
    assert "custom-cli" in codes
    overridden = next(it for it in items if it["cli_code"] == "antcode-cli")
    assert overridden["cli_name"] == "Template AntCode"
    assert overridden["cli_desc"] == "template override"
    appended = next(it for it in items if it["cli_code"] == "custom-cli")
    assert appended["cli_name"] == "Custom CLI"


def test_template_config_top_level_cli_presets_are_ignored():
    template_config = {
        "preset_capabilities": {
            "cli": [
                {
                    "cli_code": "custom-cli",
                    "cli_name": "Custom CLI",
                }
            ]
        }
    }

    codes = [
        it["cli_code"]
        for it in get_default_cli_items(
            "aicoding",
            ext_info={"template_config": template_config},
        )
    ]
    assert "custom-cli" not in codes


def test_template_config_cli_presets_are_aicoding_specific():
    template_config = {
        "bot_template_config": {
            "preset_capabilities": {
                "cli": [
                    {
                        "cli_code": "custom-cli",
                        "cli_name": "Custom CLI",
                    }
                ]
            }
        }
    }

    assert get_default_cli_items(
        "openclaw",
        ext_info={"template_config": template_config},
    ) == []


# The teclaw roster, spelled out independently of the source list. The publish
# suite's ``_install_default_mcp_catalog`` derives its mock *from*
# ``_DEFAULT_MCP_SERVERS_BY_ENGINE["teclaw"]``, so it proves only that a build
# resolves whatever the roster happens to hold — a typo'd or duplicated
# ``server_code`` would sail straight through it. This second, independent copy
# is what makes such an edit fail loudly.
TECLAW_DEFAULT_MCP_CODES = (
    "mcp.ant.lwawchat.cogmessagemcp",
    "mcp.ant.antdingopenapi.antdingreportmcpserver",
    "mcp.ant.antdingopenapi.antdinggroupmcpserver",
    "mcp.ant.lwawchat.cogdocumentmcp",
    "mcp.ant.antdingopenapi.antdingeventmcpserver",
    "mcp.ant.antdingopenapi.antdingrobotmcpserver",
    "mcp.ant.antdingopenapi.antdingmessagemcpserver",
    "mcp.ant.antdingopenapi.antdingtodomcpserver",
    "mcp.ant.faas.skylarkmcpserver.skylarkmcpserver",
    "mcp.ant.arkai.dimamcpserver",
    "mcp.ant.homistudio.recordmcp",
    "mcp.ant.rpc.dcanttouch.adminservice",
    "mcp.ant.antitmcp.antmailmcp",
    "mcp.ant.homistudio.meetmcp",
    "mcp.ant.ecb.ecb-knowledge-mcp-service",
    "hitl",
)


def test_teclaw_default_roster_shape():
    """teclaw's roster: exact codes, exact order, no dupes, local entry last."""
    codes = [s["server_code"] for s in get_default_mcp_servers("teclaw")]
    assert codes == list(TECLAW_DEFAULT_MCP_CODES)
    assert len(codes) == len(set(codes)), "duplicate server_code in the teclaw roster"
    # ``hitl`` is the only local/stdio entry and stays last, matching how the
    # other engines list it. The artifact path resolves its launch instruction
    # through LocalMCPRegistry, not MCP Center — see ``_stdio_launch_for``.
    assert codes[-1] == "hitl"


def test_teclaw_mail_and_meet_defaults_carry_display_names():
    """These two have no ``ac_skill_set_mcp`` row on Bots created before they
    joined the roster, so the Bot MCP list synthesises them from this config and
    falls back to ``server_code.split(".")[-1]`` (``antmailmcp``/``meetmcp``)
    when ``name`` is missing."""
    names = {
        s["server_code"]: s.get("name") for s in get_default_mcp_servers("teclaw")
    }
    assert names["mcp.ant.antitmcp.antmailmcp"] == "蚂蚁邮箱 MCP"
    assert names["mcp.ant.homistudio.meetmcp"] == "会议信息服务"


def test_teclaw_roster_is_its_own_bucket():
    """teclaw resolves its own defaults rather than inheriting another engine's.

    ``_resolve_default_mcp_engine_bucket`` normalizes case and delegates bucket
    overrides to the engine registry; an alias onto ``openclaw`` would silently
    swap the whole roster, so pin both the normalization and the distinctness.
    """
    assert [s["server_code"] for s in get_default_mcp_servers("TECLAW")] == list(
        TECLAW_DEFAULT_MCP_CODES
    )
    openclaw_codes = {s["server_code"] for s in get_default_mcp_servers("openclaw")}
    assert "mcp.ant.lwawchat.cogmessagemcp" not in openclaw_codes


def test_aix_archbot_is_default_only_for_coding_engines():
    code = "mcp.ant.faas.aixjiter.AixArchBotMCP"
    for engine in ("claude_code", "aicoding"):
        assert get_default_mcp_server_codes(engine).count(code) == 1
    for engine in ("openclaw", "hermes", "teclaw", "moltis"):
        assert code not in get_default_mcp_server_codes(engine)
