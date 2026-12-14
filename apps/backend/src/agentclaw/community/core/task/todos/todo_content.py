"""Normalize source Todo text into safe, structured Markdown."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable
from html.parser import HTMLParser
from typing import Any


class _MarkdownHTMLParser(HTMLParser):
    """Convert Dima/Lake HTML into Markdown without retaining raw tags."""

    _BLOCK_TAGS = {
        "p",
        "div",
        "section",
        "article",
        "header",
        "footer",
        "table",
        "tr",
    }
    _SUPPRESSED_TAGS = {"script", "style", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._list_stack: list[tuple[str, int, int]] = []
        self._link_stack: list[str | None] = []
        self._suppressed_depth = 0
        self._pre_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self._SUPPRESSED_TAGS:
            self._suppressed_depth += 1
            return
        if self._suppressed_depth:
            return
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n\n")
        elif tag == "br":
            self.parts.append("\n")
        elif tag in {"ul", "ol"}:
            initial_count = _ordered_start(attrs) - 1 if tag == "ol" else 0
            self._list_stack.append(
                (tag, initial_count, _lake_list_indent(attrs))
            )
        elif tag == "li":
            marker = "- "
            if self._list_stack:
                kind, count, indent = self._list_stack[-1]
                count += 1
                self._list_stack[-1] = (kind, count, indent)
                marker = f"{count}. " if kind == "ol" else "- "
                level = max(len(self._list_stack) - 1, indent)
                self.parts.append(f"\n{' ' * (level * 3)}{marker}")
            else:
                self.parts.append("\n- ")
        elif tag in {"strong", "b"}:
            self.parts.append("**")
        elif tag in {"em", "i"}:
            self.parts.append("_")
        elif tag == "code" and not self._pre_depth:
            self.parts.append("`")
        elif tag == "pre":
            self._pre_depth += 1
            self.parts.append("\n\n```\n")
        elif tag == "blockquote":
            self.parts.append("\n\n> ")
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append(f"\n\n{'#' * int(tag[1])} ")
        elif tag == "a":
            href = _attribute(attrs, "href")
            safe_href = href if href and _SAFE_LINK_RE.match(href.strip()) else None
            self._link_stack.append(safe_href.strip() if safe_href else None)
            if safe_href:
                self.parts.append("[")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "br" and not self._suppressed_depth:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if data and not self._suppressed_depth:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SUPPRESSED_TAGS:
            if self._suppressed_depth:
                self._suppressed_depth -= 1
            return
        if self._suppressed_depth:
            return
        if tag in self._BLOCK_TAGS:
            self.parts.append("\n\n")
        elif tag in {"ul", "ol"}:
            if self._list_stack:
                self._list_stack.pop()
        elif tag == "li":
            pass
        elif tag in {"strong", "b"}:
            self._close_inline_marker("**")
        elif tag in {"em", "i"}:
            self._close_inline_marker("_")
        elif tag == "code" and not self._pre_depth:
            self._close_inline_marker("`")
        elif tag == "pre":
            if self._pre_depth:
                self._pre_depth -= 1
            self.parts.append("\n```\n\n")
        elif tag == "blockquote":
            self.parts.append("\n\n")
        elif tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n\n")
        elif tag == "a":
            href = self._link_stack.pop() if self._link_stack else None
            if href:
                if self.parts and self.parts[-1] == "[":
                    self.parts.pop()
                else:
                    self.parts.append(f"]({href})")

    def markdown(self) -> str:
        return "".join(self.parts)

    def _close_inline_marker(self, marker: str) -> None:
        if self.parts and self.parts[-1] == marker:
            self.parts.pop()
            return
        self.parts.append(marker)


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
_HTML_TAG_RE = re.compile(
    r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*?)?\s*/?>",
    re.MULTILINE,
)
_SAFE_LINK_RE = re.compile(r"^(?:https?:|mailto:|tel:|/(?!/)|\.\.?/|\?|#)", re.I)
_RULE_RE = re.compile(r"^\s*(?:[-_*]\s*){3,}\s*$")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")


def normalize_todo_description(value: object) -> str:
    """Return one stable, safe Markdown Todo description.

    JSON and fenced transport wrappers are decoded. Dima/Lake HTML is converted
    to Markdown so headings, paragraphs, emphasis, links, and lists survive
    persistence without retaining executable HTML or Lake-only attributes.
    Existing Markdown and plain text remain readable and idempotent.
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
    value = html.unescape(value)
    if _HTML_TAG_RE.search(value):
        value = _html_to_markdown(value)
    value = _ZERO_WIDTH_RE.sub(" ", value)
    lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    output: list[str] = []
    in_fence = False
    for line in lines:
        stripped = line.rstrip()
        if stripped.lstrip().startswith("```"):
            in_fence = not in_fence
        if _RULE_RE.match(stripped) and not in_fence:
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


def _html_to_markdown(value: str) -> str:
    parser = _MarkdownHTMLParser()
    parser.feed(value)
    parser.close()
    return html.unescape(parser.markdown())


def _attribute(attrs: list[tuple[str, str | None]], name: str) -> str | None:
    for key, value in attrs:
        if key.lower() == name:
            return value
    return None


def _nonnegative_int_attribute(
    attrs: list[tuple[str, str | None]], name: str
) -> int:
    raw = _attribute(attrs, name)
    if raw is None:
        return 0
    try:
        value = int(raw)
    except ValueError:
        return 0
    return max(value, 0)


def _lake_list_indent(attrs: list[tuple[str, str | None]]) -> int:
    return _nonnegative_int_attribute(attrs, "data-lake-indent")


def _ordered_start(attrs: list[tuple[str, str | None]]) -> int:
    return max(_nonnegative_int_attribute(attrs, "start"), 1)


def _has_content(value: object) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list)):
        return bool(normalize_todo_description(value))
    return value is not None


def _join(parts: Iterable[str], separator: str) -> str:
    normalized = [part.strip() for part in parts if isinstance(part, str)]
    return separator.join(part for part in normalized if part).strip()
