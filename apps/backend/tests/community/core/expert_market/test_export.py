"""Expert export: a self-contained document, and the refusals around it.

An expert has no reference spelling in the manifest grammar — the declarable
source protocols are git, oss and bot — so its document carries the persona as
inline content and declares no source at all. These cases pin that shape, the
warnings derived from the catalogue row, and the refusals that must happen here
rather than surfacing later as an opaque manifest error.
"""

import json

import yaml

import pytest

from agentclaw.community.core.bot_config_manifest.schema.limits import (
    MAX_DOCUMENT_BYTES,
)
from agentclaw.community.core.expert_market.export import (
    ExpertExportNotAdaptable,
    ExpertManifestExporter,
    IDENTITY_FILE_NAME,
    WARN_MCP,
    WARN_RESOURCES,
    WARN_SELF_CONTAINED,
    WARN_SKILLS,
)


def _row(identities, manifest=None, sources=True):
    """A catalogue row as ``ExpertCatalogService.get`` returns it."""
    template = {
        "schema_version": 1,
        "manifest": manifest if manifest is not None else {"identity": []},
    }
    if sources:
        template["sources"] = {
            "aiworkbench": {
                "protocol": "git",
                "url": "https://example.invalid/experts.git",
                "ref": "a" * 40,
                "mode": "strict",
            }
        }
    return {"identity": identities, "manifest_template": template}


def _doc(export):
    return yaml.safe_load(export.document)


def test_identity_is_inline_and_sources_are_dropped():
    export = ExpertManifestExporter().render(
        expert_id="reviewer",
        value=_row([{"type": "SOUL.md", "content": "be exacting"}]),
    )
    document = _doc(export)

    # No source at all: the template's git source pointed at the expert repo,
    # and keeping it would reintroduce the fetch a self-contained export exists
    # to remove.
    assert "sources" not in document
    identity = document["manifest"]["identity"]
    assert len(identity) == 1
    # The declared name is kept — not renamed to a fold target.
    assert identity[0]["type"] == "SOUL.md"
    assert identity[0]["content"] == "be exacting"


def test_each_declared_file_keeps_its_own_entry():
    """Three files stay three entries, in author order.

    Folding them into one AGENTS.md is a lossy transform: the reader can no
    longer tell one file from another, and headings are invented that the author
    never wrote. Every name here is legal for an openclaw bot, so there is
    nothing to fold.
    """
    export = ExpertManifestExporter().render(
        expert_id="reviewer",
        value=_row(
            [
                {"type": "AGENTS.md", "content": "what I do"},
                {"type": "SOUL.md", "content": "how I behave"},
                {"type": "IDENTITY.md", "content": "who I am"},
            ]
        ),
    )
    identity = _doc(export)["manifest"]["identity"]

    assert [entry["type"] for entry in identity] == [
        "AGENTS.md", "SOUL.md", "IDENTITY.md",
    ]
    assert [entry["content"] for entry in identity] == [
        "what I do", "how I behave", "who I am",
    ]
    # No synthesised headings: each body is exactly what the author wrote.
    assert not any(entry["content"].startswith("# ") for entry in identity)


def test_a_declared_file_name_is_never_renamed():
    export = ExpertManifestExporter().render(
        expert_id="reviewer",
        value=_row([{"type": "SOUL.md", "content": "solo"}]),
    )
    identity = _doc(export)["manifest"]["identity"]

    assert [entry["type"] for entry in identity] == ["SOUL.md"]
    assert identity[0]["content"] == "solo"


def test_claude_code_folds_because_its_legal_set_is_one_file():
    """The only engine that folds: it accepts CLAUDE.md alone."""
    value = _row(
        [
            {"type": "AGENTS.md", "content": "what I do"},
            {"type": "SOUL.md", "content": "how I behave"},
        ]
    )
    value["engine"] = "claude_code"

    identity = _doc(ExpertManifestExporter().render(
        expert_id="cc", value=value)).get("manifest", {}).get("identity") or []

    assert [entry["type"] for entry in identity] == ["CLAUDE.md"]
    content = identity[0]["content"]
    assert "# AGENTS.md" in content and "# SOUL.md" in content
    assert content.index("what I do") < content.index("how I behave")


def test_a_file_with_no_text_is_dropped_but_empty_is_not_an_error():
    export = ExpertManifestExporter().render(
        expert_id="partial",
        value=_row([
            {"type": "AGENTS.md", "content": "real"},
            {"type": "SOUL.md", "content": "   "},
        ]),
    )

    identity = _doc(export)["manifest"]["identity"]
    assert [entry["type"] for entry in identity] == ["AGENTS.md"]


def test_expert_without_identity_is_refused():
    with pytest.raises(ExpertExportNotAdaptable, match="no identity"):
        ExpertManifestExporter().render(expert_id="empty", value=_row([]))


def test_document_over_the_manifest_limit_is_refused_by_name():
    oversized = "x" * (MAX_DOCUMENT_BYTES + 1)

    with pytest.raises(ExpertExportNotAdaptable, match=str(MAX_DOCUMENT_BYTES)):
        ExpertManifestExporter().render(
            expert_id="huge",
            value=_row([{"type": "SOUL.md", "content": oversized}]),
        )


def test_warnings_name_what_the_document_does_not_carry():
    value = _row(
        [{"type": "SOUL.md", "content": "x"}],
        manifest={
            "identity": [],
            "skills": [{"name": "review"}],
            "mcp": [{"server_code": "code-review"}],
            "resources": [{"path": "workspace/"}],
        },
    )
    warnings = ExpertManifestExporter().render(expert_id="rich", value=value).warnings

    assert WARN_SKILLS in warnings
    assert WARN_MCP in warnings
    assert WARN_RESOURCES in warnings
    assert WARN_SELF_CONTAINED in warnings


def test_identity_only_expert_warns_only_about_its_self_containment():
    warnings = ExpertManifestExporter().render(
        expert_id="lean",
        value=_row([{"type": "SOUL.md", "content": "x"}]),
    ).warnings

    assert warnings == (WARN_SELF_CONTAINED,)


def test_export_is_deterministic():
    exporter = ExpertManifestExporter()
    value = _row([{"type": "SOUL.md", "content": "same"}])

    first = exporter.render(expert_id="x", value=value)
    second = exporter.render(expert_id="x", value=value)

    assert first.document == second.document
    assert first.warnings == second.warnings


def test_template_document_is_not_mutated():
    """The catalogue row is shared state; rendering must not write through to it."""
    value = _row([{"type": "SOUL.md", "content": "x"}])
    before = json.dumps(value["manifest_template"], sort_keys=True)

    ExpertManifestExporter().render(expert_id="x", value=value)

    assert json.dumps(value["manifest_template"], sort_keys=True) == before

def test_the_document_is_yaml_not_json():
    """The surface publishes a YAML document, and must render one.

    JSON is also valid YAML, so a JSON body parses either way and nothing else
    in this file notices — which is exactly how a one-line document of braces
    shipped under a 能力配置 YAML label. Assert the shape a reader sees.
    """
    export = ExpertManifestExporter().render(
        expert_id="reviewer",
        value=_row([
            {"type": "AGENTS.md", "content": "first"},
            {"type": "SOUL.md", "content": "second"},
        ]),
    )

    document = export.document
    # A block-style YAML document spans lines and uses `key: value`, not braces.
    assert "\n" in document
    assert not document.lstrip().startswith("{")
    assert document.startswith("schema_version:")
    # And it still round-trips to the same structure.
    assert yaml.safe_load(document)["manifest"]["identity"][0]["type"] == IDENTITY_FILE_NAME


def test_an_expert_persona_stays_readable_in_block_style():
    """A persona with newlines reads as YAML block text, not an escaped line.

    `allow_unicode` alone would not catch a JSON body — `json.dumps` with
    `ensure_ascii=False` also keeps Chinese literal. What distinguishes the two
    is that a multi-line persona becomes an indented block rather than one
    escaped `\\n` run.
    """
    export = ExpertManifestExporter().render(
        expert_id="cn",
        value=_row([{"type": "AGENTS.md", "content": "# 专家\n\n第一行\n第二行"}]),
    )

    assert "你是后端架构师" not in export.document  # not this fixture
    assert "第一行" in export.document
    # Two real lines, not one line with an escaped newline sequence.
    assert "\\n" not in export.document
    lines = [ln for ln in export.document.splitlines() if "第一行" in ln or "第二行" in ln]
    assert len(lines) == 2, export.document


def test_a_persona_body_renders_as_a_literal_block():
    """`|` block, not a quoted scalar.

    PyYAML's default folds a multi-line string into a single-quoted scalar whose
    every newline needs a blank line plus a continuation line — so a persona's
    `\\n\\n` came out as two empty lines, and every line carried the block's
    alignment indent.
    """
    export = ExpertManifestExporter().render(
        expert_id="reviewer",
        value=_row([{"type": "AGENTS.md", "content": "line one\n\nline two\n"}]),
    )

    lines = export.document.splitlines()
    assert any(ln.strip() == "content: |" for ln in lines), export.document
    # Exactly one blank line between the two paragraphs, and the value reads
    # back unchanged — a block scalar indents its content, so compare the parsed
    # value rather than the raw text.
    body = yaml.safe_load(export.document)["manifest"]["identity"][0]["content"]
    assert body == "line one\n\nline two\n"
    assert export.document.count("\n\n") == 1, export.document


def test_the_document_round_trips_to_the_exact_persona():
    """Formatting is cosmetic only if the value survives byte for byte."""
    body = (
        "# AGENTS.md\n\n# 专家\n\n## 职责\n\n- 交付：接口。\n"
        "- 边界：无权限。\n\n## 参考\n\n正文。\n"
    )
    export = ExpertManifestExporter().render(
        expert_id="rt",
        value=_row([{"type": "AGENTS.md", "content": body}]),
    )

    parsed = yaml.safe_load(export.document)

    assert parsed["manifest"]["identity"][0]["content"] == body


def test_no_line_carries_a_stray_alignment_indent():
    """The persona's own indentation survives; nothing is added on top."""
    export = ExpertManifestExporter().render(
        expert_id="indent",
        value=_row([{"type": "AGENTS.md", "content": "# top\n\nbody\n"}]),
    )

    for line in export.document.splitlines():
        if line.strip() in ("# top", "body"):
            # Only the literal block's own content indent (6 spaces), never the
            # 6 + alignment that the quoted form produced.
            assert len(line) - len(line.lstrip()) == 6, repr(line)
