"""Normalize source Todo text into human-readable persisted or displayed text."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable
from html.parser import HTMLParser
from typing import Any


class _TextHTMLParser(HTMLParser):
    """Convert block-oriented HTML to text without dropping meaningful breaks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in {
            "br",
            "p",
            "div",
            "section",
            "article",
            "header",
            "footer",
            "table",
            "pre",
        }:
            self.parts.append("\n")
        elif tag in {"ul", "ol"}:
            self.parts.append("\n")
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag == "tr":
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" ")
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if tag == "br":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {
            "p",
            "div",
            "section",
            "article",
            "header",
            "footer",
            "table",
            "pre",
        }:
            self.parts.append("\n")
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n")

    def text(self) -> str:
        return "".join(self.parts)


_JSON_DESCRIPTION_KEYS = (
    "description",
    "content",
    "text",
    "value",
    "body",
    "summary",
    "markdown",
    "html",
)
_CODE_OPEN_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*\n?", re.MULTILINE)
_CODE_CLOSE_RE = re.compile(r"\n?\s*```\s*$")
_BOLD_RE = re.compile(r"\*{2}([^*\n]+?)\*{2}", re.MULTILINE)
_ITALIC_RE = re.compile(r"(?<!\S[*_])([*_])(?!\s)([^*_\n]+?)\1(?![\S*_])")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*")
_BLOCKQUOTE_RE = re.compile(r"^\s{0,3}>\s?")
_LIST_RE = re.compile(r"^(\s*)[*+-]\s+")
_ORDERED_LIST_RE = re.compile(r"^(\s*)\d+[.)]?\s+")
_RULE_RE = re.compile(r"^\s*(?:[-_*]\s*){3,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}.*\|.*$")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")


def normalize_todo_description(value: object) -> str:
    """Return one stable, human-readable Todo description.

    This is narrowly scoped to Todo ``description``. It removes transport
    formatting (HTML, JSON, and Markdown decoration) while retaining paragraphs,
    list structure, and textual content. Import-time calls normalize new rows;
    read projections normalize rows written before this guard.
    """
    return _normalize_value(value)


def _normalize_value(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return _normalize_string(value)
    if isinstance(value, dict):
        return _normalize_mapping(value)
    if isinstance(value, list):
        return _normalize_sequence(value)
    text = str(value).strip()
    if text in {"None", "[]", "{}"}:
        return ""
    return _normalize_string(text)


def _normalize_mapping(value: dict[str, Any]) -> str:
    for key in _JSON_DESCRIPTION_KEYS:
        if key in value and _has_content(value[key]):
            return _normalize_value(value[key])
    return _join((_normalize_value(item) for item in value.values()), "\n")


def _normalize_sequence(value: list[Any]) -> str:
    return _join((_normalize_value(item) for item in value), "\n")


def _normalize_string(raw: str) -> str:
    value = raw.strip()
    if not value or value == "None":
        return ""
    decoded = _decode_json_text(value)
    if decoded is None and value.startswith("```"):
        decoded = _decode_json_text(_without_code_fence(value))
    if decoded is not None:
        return decoded
    value = _html_to_text(value)
    value = _markdown_to_text(value)
    value = _ZERO_WIDTH_RE.sub(" ", value)
    lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    output: list[str] = []
    for line in lines:
        stripped = line.rstrip()
        if _RULE_RE.match(stripped) or _TABLE_SEP_RE.match(stripped):
            continue
        if not stripped:
            if output and output[-1] == "":
                continue
            output.append("")
            continue
        output.append(stripped)
    return "\n".join(output).strip()


def _decode_json_text(value: str) -> str | None:
    if len(value) < 2 or value[0] not in "{[":
        return None
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(decoded, (dict, list)):
        return None
    return _normalize_value(decoded)


def _without_code_fence(value: str) -> str:
    lines = value.strip().splitlines()
    if not lines:
        return ""
    if lines[0].lstrip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _html_to_text(value: str) -> str:
    parser = _TextHTMLParser()
    parser.feed(value)
    parser.close()
    text = "".join(parser.parts + ["\n"])
    return html.unescape(text)


def _markdown_to_text(value: str) -> str:
    value = _CODE_OPEN_RE.sub("", value)
    value = _CODE_CLOSE_RE.sub("", value)
    value = _BOLD_RE.sub(r"\1", value)
    value = _ITALIC_RE.sub(r"\2", value)
    value = _INLINE_CODE_RE.sub(r"\1", value)
    value = _ORDERED_LIST_RE.sub(r"\g<1>1. ", value)
    value = _LIST_RE.sub(r"\g<1>- ", value)

    lines: list[str] = []
    for line in value.split("\n"):
        processed = _HEADING_RE.sub("", line, count=1)
        processed = _BLOCKQUOTE_RE.sub("", processed, count=1)
        lines.append(processed)
    return "\n".join(lines)


def _has_content(value: object) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list)):
        return bool(normalize_todo_description(value))
    return value is not None


def _join(parts: Iterable[str], separator: str) -> str:
    normalized = [part.strip() for part in parts if isinstance(part, str)]
    return separator.join(part for part in normalized if part).strip()
