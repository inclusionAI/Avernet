"""DSL sequence lexing is independent of HTML comment syntax."""

import json

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.parser import (
    parse,
)


@pytest.mark.parametrize(
    "whitespace",
    [
        "",
        " ",
        "\t",
        "\n",
        "\r\n",
        "\v\f",
        "\u0085",
        "\u00a0",
        "\u2028\u2029",
        "\u3000",
        "\x1c\x1d\x1e\x1f",
    ],
)
def test_sequence_operator_preserves_ast_with_or_without_whitespace(whitespace):
    source = (
        whitespace
        + whitespace.join(["single()", "-->", "open()", "-->", "single()"])
        + whitespace
    )
    assert parse(source) == parse("sequence(single(),open(),single())")


@pytest.mark.parametrize(
    ("source", "explicit_sequence"),
    [
        (
            "parallel(single()-->open(),single())",
            "parallel(sequence(single(),open()),single())",
        ),
        (
            "swarm(stage_body=single() --> open())",
            "swarm(stage_body=sequence(single(),open()))",
        ),
        (
            "single(data=[single()-->open()])",
            "single(data=[sequence(single(),open())])",
        ),
        (
            'single(data={"body":single()-->open()})',
            'single(data={"body":sequence(single(),open())})',
        ),
    ],
)
def test_sequence_operator_is_recognized_inside_nested_expressions(
    source, explicit_sequence
):
    assert parse(source) == parse(explicit_sequence)


@pytest.mark.parametrize(
    "literal",
    [
        "-->",
        "--!>",
        "<!-- comment -->",
        "<!-- comment --!>",
        'quoted "-->" and \\ backslash',
        "first\n-->\tlast",
    ],
)
def test_operator_and_comment_text_inside_json_strings_stays_literal(literal):
    result = parse(f"single(objective={json.dumps(literal)}) --> single()")
    assert result == {
        "method": "sequence",
        "args": [
            {"method": "single", "args": [], "params": {"objective": literal}},
            {"method": "single", "args": [], "params": {}},
        ],
        "params": {},
    }


@pytest.mark.parametrize("operator", ["--!>", "->", "-- >", "- ->", "--\n>"])
def test_invalid_sequence_operator_spellings_are_rejected(operator):
    with pytest.raises(Invalid, match=r"invalid DSL token at offset 8$"):
        parse(f"single() {operator} single()")


@pytest.mark.parametrize("ending", ["-->", "--!>"])
@pytest.mark.parametrize(
    "source_template",
    [
        "{comment} single()",
        "single() {comment} --> single()",
        "single() --> {comment} single()",
        "single() {comment}",
    ],
)
def test_html_comments_are_not_dsl_syntax(ending, source_template):
    comment = f"<!-- comment {ending}"
    with pytest.raises(Invalid, match="invalid DSL token"):
        parse(source_template.format(comment=comment))


def test_negative_numbers_and_json_literals_are_unchanged():
    result = parse(
        'single(data=[-1,-0.5,-2e-3,3E+2,true,false,null,{"number":-4}],'
        "objective=$bindings.goal) --> single()"
    )
    assert result["args"][0]["params"] == {
        "data": [-1, -0.5, -0.002, 300.0, True, False, None, {"number": -4}],
        "objective": {"ref": "bindings.goal"},
    }


@pytest.mark.parametrize(
    ("source", "offset"),
    [(" \t!", 0), ("single() \t!", 8), ("single() \t-->\n!", 13)],
)
def test_invalid_token_offset_keeps_preceding_whitespace(source, offset):
    with pytest.raises(Invalid, match=rf"invalid DSL token at offset {offset}$"):
        parse(source)
