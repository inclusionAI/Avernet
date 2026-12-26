#!/usr/bin/env python3
"""Validate Evidence paths listed in Backend and BaaS ADRs.

Paths resolve against the allowed app and repository roots, follow globs and
brace expansion without leaving those roots, and reject unresolved or escaping
targets. The structural ADR gate imports this module explicitly because the
gate runs under isolated Python without its script directory on sys.path.
"""

import fnmatch
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
INDENTED_FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
KNOWN_TOP_LEVEL_FILES = frozenset(
    {
        "README.md",
        "README.zh-CN.md",
        "justfile",
        "pyproject.toml",
        "pytest.ini",
        "uv.lock",
    }
)
EVIDENCE_LABEL = re.compile(
    r"^\s*(?:[-*+]|\d+[.)])?\s*(?:\*\*|__)?"
    r"(community|enterprise)(?:\*\*|__)?\s*:\s*"
    r"(?:\*\*|__)?\s*(.*)$",
    re.IGNORECASE,
)
ITEM_START = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
INLINE_CODE = re.compile(r"`+([^`]+)`+")
INLINE_LABEL = re.compile(
    r"(?:\*\*|__)?\b(community|enterprise)\b(?:\*\*|__)?"
    r"\s*:\s*(?:\*\*|__)?",
    re.IGNORECASE,
)
TOP_LEVEL_GLOB = re.compile(r"^[A-Za-z0-9_.-]+[*?\[][A-Za-z0-9_.*?\[\]-]*$")
MAX_BRACE_EXPANSIONS = 256


class BraceExpansionError(ValueError):
    """Raised when a brace expression expands beyond the safety limit."""


def fence_mask(lines, pattern=FENCE, indented=False):
    mask = []
    fence = ""
    opening = None
    opening_indent = 0
    for index, line in enumerate(lines):
        if fence and indented and line.strip():
            indent = line_indent(line)
            if indent < opening_indent and not pattern.match(line):
                fence = ""
                opening = None
                opening_indent = 0
        marker = pattern.match(line)
        if marker:
            token = marker[1]
            if not fence:
                fence = token
                opening = index
                opening_indent = line_indent(line) if indented else 0
            elif (
                token[0] == fence[0]
                and len(token) >= len(fence)
                and not marker[2].strip()
            ):
                fence = ""
                opening = None
                opening_indent = 0
            mask.append(True)
        else:
            mask.append(bool(fence))
    if fence and opening is not None and indented:
        if line_indent(lines[opening]) >= 4:
            for index in range(opening, len(mask)):
                mask[index] = False
    return mask


def line_indent(line):
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def _split_brace_options(content):
    options = []
    buffer = []
    depth = 0
    for index, char in enumerate(content):
        if char == "[" and "]" in content[index + 1 :]:
            depth += 1
        elif char == "]" and depth:
            depth -= 1
        elif char == "," and depth == 0:
            options.append("".join(buffer).strip())
            buffer = []
            continue
        buffer.append(char)
    options.append("".join(buffer).strip())
    return options


def expand_braces(token):
    results = [token]
    while True:
        changed = False
        expanded = []
        for current in results:
            matches = list(re.finditer(r"\{([^{}]*)\}", current))
            match = next(
                (item for item in matches if "," in item.group(1)), None
            )
            if not match:
                expanded.append(current)
                continue
            changed = True
            for option in _split_brace_options(match.group(1)):
                if len(expanded) >= MAX_BRACE_EXPANSIONS:
                    raise BraceExpansionError(
                        f"brace expansion exceeds {MAX_BRACE_EXPANSIONS} alternatives"
                    )
                expanded.append(
                    current[: match.start()] + option + current[match.end() :]
                )
        results = list(dict.fromkeys(expanded))
        if not changed:
            return results


def split_paths(span):
    parts = []
    buffer = []
    depth = 0
    index = 0
    lowered = span.lower()
    while index < len(span):
        char = span[index]
        if (char == "{" and "}" in span[index + 1 :]) or (
            char == "[" and "]" in span[index + 1 :]
        ):
            depth += 1
        elif char in "}]":
            depth = max(depth - 1, 0)
        separator = next(
            (
                word
                for word in (" and ", " or ")
                if lowered.startswith(word, index)
            ),
            None,
        )
        if depth == 0 and separator:
            parts.append("".join(buffer))
            buffer = []
            index += len(separator)
            continue
        if depth == 0 and char in ",;":
            parts.append("".join(buffer))
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    parts.append("".join(buffer))
    return parts


def evidence_blocks(body):
    blocks = []
    current = []
    block_indent = 0
    pending_blank = False
    mask = fence_mask(body, INDENTED_FENCE, indented=True)

    def flush():
        nonlocal current
        if current:
            blocks.append(current)
            current = []

    for line, fenced in zip(body, mask):
        if fenced:
            pending_blank = True
            continue
        if not line.strip():
            pending_blank = True
            continue
        indent = line_indent(line)
        label = EVIDENCE_LABEL.match(line)
        item = ITEM_START.match(line)
        if indent >= 4 and (not current or pending_blank):
            active_parent = bool(
                current
                and (
                    EVIDENCE_LABEL.match(current[0])
                    or ITEM_START.match(current[0])
                )
            )
            code_indent = (
                line_indent(current[0]) + 6 if active_parent else 4
            )
            if not active_parent or indent >= code_indent:
                flush()
                pending_blank = True
                continue
        if label:
            flush()
            current = [line]
            block_indent = indent
            pending_blank = False
            continue
        if not current:
            current = [line]
            block_indent = indent
            pending_blank = False
            continue
        if pending_blank:
            if indent > block_indent or (
                indent == block_indent and block_indent > 0 and not item
            ):
                current.append(line)
            else:
                flush()
                current = [line]
                block_indent = indent
            pending_blank = False
            continue
        if item and indent <= block_indent:
            flush()
            current = [line]
            block_indent = indent
            continue
        current.append(line)
    flush()
    return blocks


def top_level_dirs(base):
    try:
        return {
            entry.name
            for entry in base.iterdir()
            if entry.name != ".git"
            and (entry.is_dir() or entry.is_symlink())
        }
    except OSError:
        return set()


def top_level_files(base):
    try:
        return {
            entry.name
            for entry in base.iterdir()
            if entry.name != ".git"
            and (entry.is_file() or entry.is_symlink())
        }
    except OSError:
        return set()


def _has_glob_bracket(piece):
    classes = re.findall(r"\[([^\]]*)\]", piece)
    return any(not content.isdigit() for content in classes)


def is_full_path(piece, app_root, roots=None):
    if "${" in piece or "{{" in piece:
        return False
    if piece.startswith(("./", "../")) or piece in (".", ".."):
        return True
    parts = piece.split("/")
    if "/" not in piece:
        top_level_files_all = (
            top_level_files(app_root)
            | top_level_files(ROOT)
            | KNOWN_TOP_LEVEL_FILES
        )
        if piece in top_level_files_all:
            return True
        if piece.startswith("{"):
            expanded = expand_braces(piece)
            return len(expanded) > 1 and any(
                "/" in option
                or is_full_path(clean_path_token(option), app_root, roots)
                for option in expanded
            )
        if piece.startswith(("*", "?")):
            return "." in piece
        if piece.startswith("["):
            return (
                "." in piece
                or "*" in piece[1:]
                or "?" in piece[1:]
                or "[" in piece[1:]
            )
        if "{" in piece and "," in piece:
            expanded = expand_braces(piece)
            return len(expanded) > 1 and any(
                is_full_path(clean_path_token(option), app_root, roots)
                for option in expanded
            )
        if "[" in piece and not _has_glob_bracket(piece):
            return False
        return bool(TOP_LEVEL_GLOB.match(piece)) and (
            "*" in piece or "." in piece
        )
    first = parts[0]
    if any(char in first for char in "*?[{"):
        return True
    return first in (
        top_level_dirs(app_root)
        | top_level_dirs(ROOT)
        | top_level_files(app_root)
        | top_level_files(ROOT)
        | KNOWN_TOP_LEVEL_FILES
    ) or parts[-1] in (".", "..")


def _strip_trailing_punctuation(token):
    token = token.rstrip(" \t")
    while token and token[-1] in ".,;:":
        if token[-1] == ".":
            segment = token.rsplit("/", 1)[-1]
            if segment in (".", ".."):
                break
        token = token[:-1]
    return token.rstrip(" \t")


def _strip_line_suffix(token):
    return re.sub(r"(?::\d+(?:-\d+)?)+$", "", token)


def _strip_outer_fragment(token):
    depth = 0
    for index, char in enumerate(token):
        if char == "{" and "}" in token[index + 1 :]:
            depth += 1
        elif char == "}" and depth:
            depth -= 1
        elif char == "#" and depth == 0:
            return token[:index]
    return token


def clean_path_token(token, strip_fragment=True):
    candidate = token.strip()
    if strip_fragment:
        candidate = candidate.split("#", 1)[0]
    candidate = _strip_trailing_punctuation(candidate)
    candidate = _strip_line_suffix(candidate)
    candidate = _strip_trailing_punctuation(candidate)
    candidate = _strip_line_suffix(candidate)
    return _strip_trailing_punctuation(candidate)


def _mid_token_break(span, continuation):
    tail = span.rstrip()
    if tail.endswith(("/", ",", ";", "-", "_")):
        return True
    if not tail.endswith("."):
        return False
    segment = tail.rsplit("/", 1)[-1]
    if "." not in segment[:-1]:
        return True
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+", continuation))


def has_space_outside_braces(text):
    depth = 0
    for char in text:
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(depth - 1, 0)
        elif char.isspace() and depth == 0:
            return True
    return False


def evidence_entries(body, app_root):
    entries = []
    for block in evidence_blocks(body):
        first = block[0]
        label = "unlabeled"
        match = EVIDENCE_LABEL.match(first)
        if match:
            label = match.group(1).lower()
            first = match.group(2)
        text = "\n".join([first] + block[1:])
        spans = []
        previous_end = 0
        current_label = label
        for inline_match in INLINE_CODE.finditer(text):
            between = text[previous_end : inline_match.start()]
            labels = list(INLINE_LABEL.finditer(between))
            if labels:
                current_label = labels[-1].group(1).lower()
            spans.append((current_label, inline_match.group(1)))
            previous_end = inline_match.end()
        for span_label, raw in spans:
            if span_label == "enterprise":
                continue
            roots = (
                [app_root]
                if span_label == "community"
                else [app_root, ROOT]
            )
            lines = raw.splitlines()
            span = lines[0].rstrip() if lines else ""
            for continuation in lines[1:]:
                part = continuation.strip()
                if not part:
                    continue
                if re.match(r"(?:and|or)\s+", part, re.IGNORECASE):
                    span += " " + part
                elif _mid_token_break(span, part) and not part.startswith("/"):
                    span += part
                elif part.startswith(","):
                    span += part
                elif re.search(r"(?:^|\s)(?:and|or)$", span.rstrip(), re.IGNORECASE):
                    span += " " + part
                else:
                    span += " and " + part
            for raw_piece in split_paths(span):
                piece = clean_path_token(
                    _strip_outer_fragment(raw_piece.strip()),
                    strip_fragment=False,
                )
                if (
                    not piece
                    or piece.startswith(("/", "#"))
                    or "://" in piece
                ):
                    continue
                if has_space_outside_braces(piece):
                    continue
                if not is_full_path(piece, app_root, roots):
                    continue
                for expanded in expand_braces(piece):
                    path = clean_path_token(expanded)
                    if (
                        not path
                        or path.startswith(("/", "#"))
                        or "://" in path
                        or any(char in path for char in "<>|\n\r\t")
                    ):
                        continue
                    if " " in path:
                        if not ("{" in piece and "," in piece):
                            continue
                    entries.append((span_label, path))
    return entries


def resolve_path(path):
    try:
        return path.resolve(), False
    except (OSError, RuntimeError, ValueError):
        return None, True


def within(path, root, resolved_path=None):
    resolved = resolved_path
    if resolved is None:
        resolved, failed = resolve_path(path)
        if failed:
            return False
    try:
        resolved.relative_to(root.resolve())
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _inside_any(resolved, roots):
    return any(within(resolved, allowed, resolved) for allowed in roots)


def _lexically_within(base, target):
    try:
        Path(os.path.abspath(target)).relative_to(base.resolve())
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _directory_key(path):
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino)


def _has_dangling_symlink(base, parts):
    current = base
    for part in parts:
        current = current / part
        try:
            if not current.is_symlink():
                continue
        except OSError:
            continue
        resolved, failed = resolve_path(current)
        if failed:
            return True
        try:
            if not resolved.exists():
                return True
        except OSError:
            return True
    return False


def safe_glob(base, piece, roots):
    """Expand a glob without traversing directories outside the allowed roots."""
    dir_only = piece.endswith("/")
    parts = [part for part in piece.split("/") if part not in ("", ".")]
    index = 0
    while index < len(parts) and not any(char in parts[index] for char in "*?["):
        index += 1
    prefix = base.joinpath(*parts[:index]) if index else base
    start, failed = resolve_path(prefix)
    if failed:
        return [], False, True
    if not _inside_any(start, roots):
        return [], True, False
    try:
        if not prefix.exists():
            if _has_dangling_symlink(base, parts[:index]):
                return [], False, True
            return [], False, False
    except OSError:
        if _has_dangling_symlink(base, parts[:index]):
            return [], False, True
        return [], False, False
    remaining = parts[index:]
    hits = []
    escaped = False
    unresolved = False
    saw_failure = False
    visited = set()
    key = _directory_key(start)
    if key is not None:
        visited.add((key, 0))

    def walk(directory, position):
        nonlocal escaped, unresolved, saw_failure
        if position >= len(remaining):
            try:
                if directory.exists() and (not dir_only or directory.is_dir()):
                    hits.append(directory)
            except OSError:
                pass
            return
        part = remaining[position]
        if part == "**":
            walk(directory, position + 1)
            try:
                entries = list(os.scandir(directory))
            except OSError:
                return
            final_component = position == len(remaining) - 1
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                candidate = Path(entry.path)
                resolved, candidate_failed = resolve_path(candidate)
                if candidate_failed:
                    saw_failure = True
                    unresolved = True
                    continue
                try:
                    target_exists = resolved.exists()
                    candidate_is_link = candidate.is_symlink()
                except OSError:
                    target_exists = False
                    candidate_is_link = True
                if not _inside_any(resolved, roots):
                    try:
                        if final_component:
                            if (
                                not dir_only
                                or resolved.is_dir()
                                or (candidate_is_link and not target_exists)
                            ):
                                escaped = True
                        elif resolved.is_dir() or (
                            candidate_is_link and not target_exists
                        ):
                            escaped = True
                    except OSError:
                        pass
                    continue
                if not target_exists:
                    if candidate_is_link:
                        unresolved = True
                    continue
                try:
                    if final_component:
                        walk(resolved, position + 1)
                    if not resolved.is_dir():
                        continue
                except OSError:
                    continue
                child_key = _directory_key(resolved)
                state = (child_key, position)
                if state in visited:
                    continue
                if child_key is not None:
                    visited.add(state)
                walk(resolved, position)
            return
        if part == "..":
            candidate = directory.parent
            resolved, candidate_failed = resolve_path(candidate)
            if candidate_failed:
                saw_failure = True
                unresolved = True
                return
            if not _inside_any(resolved, roots):
                escaped = True
                return
            try:
                if resolved.is_dir():
                    walk(resolved, position + 1)
            except OSError:
                pass
            return
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") and not part.startswith("."):
                continue
            if not fnmatch.fnmatchcase(entry.name, part):
                continue
            candidate = Path(entry.path)
            resolved, candidate_failed = resolve_path(candidate)
            if candidate_failed:
                saw_failure = True
                unresolved = True
                continue
            try:
                target_exists = resolved.exists()
                candidate_is_link = candidate.is_symlink()
            except OSError:
                target_exists = False
                candidate_is_link = True
            if not _inside_any(resolved, roots):
                if position == len(remaining) - 1:
                    try:
                        if candidate.exists() or candidate.is_symlink():
                            escaped = True
                    except OSError:
                        pass
                else:
                    try:
                        if resolved.is_dir() or (
                            candidate_is_link and not target_exists
                        ):
                            escaped = True
                    except OSError:
                        pass
                continue
            if not target_exists:
                if candidate_is_link:
                    unresolved = True
                continue
            if position == len(remaining) - 1:
                try:
                    exists = candidate.exists()
                    is_dir = candidate.is_dir()
                except OSError:
                    unresolved = True
                    continue
                if not exists:
                    if candidate.is_symlink():
                        unresolved = True
                    continue
                if dir_only and not is_dir:
                    continue
                hits.append(candidate)
                continue
            try:
                if not resolved.is_dir():
                    continue
            except OSError:
                continue
            walk(resolved, position + 1)

    walk(start, 0)
    if not hits and saw_failure:
        unresolved = True
    return hits, escaped, unresolved


def check_evidence(app_root, name, body):
    errors = []
    try:
        entries = evidence_entries(body, app_root)
    except BraceExpansionError as error:
        return [f"{name}: Evidence {error}"]
    for label, piece in entries:
        roots = [app_root] if label == "community" else [app_root, ROOT]
        matched = False
        escaped = False
        unresolved = False
        any_contained = False
        is_glob = any(char in piece for char in "*?[")
        for base in roots:
            target = base / piece
            resolved, failed = resolve_path(target)
            if failed:
                unresolved = True
                continue
            if not any(within(target, allowed, resolved) for allowed in roots):
                if _lexically_within(base, target):
                    escaped = True
                continue
            any_contained = True
            if is_glob:
                try:
                    if target.exists() and (
                        not piece.endswith("/") or target.is_dir()
                    ):
                        matched = True
                except OSError:
                    pass
                hits, glob_escaped, glob_unresolved = safe_glob(
                    base, piece, roots
                )
                if glob_escaped:
                    escaped = True
                existing = []
                for hit in hits:
                    try:
                        if hit.exists():
                            existing.append(hit)
                    except OSError:
                        continue
                if glob_unresolved:
                    unresolved = True
                if not existing:
                    continue
                bad_hit = False
                for hit in existing:
                    hit_resolved, hit_failed = resolve_path(hit)
                    if hit_failed or not any(
                        within(hit, allowed, hit_resolved) for allowed in roots
                    ):
                        bad_hit = True
                        break
                if bad_hit:
                    escaped = True
                else:
                    matched = True
                continue
            try:
                exists = target.exists()
            except OSError:
                exists = False
            if exists and (not piece.endswith("/") or target.is_dir()):
                matched = True
        if matched and not escaped and not unresolved:
            continue
        if unresolved:
            errors.append(
                f"{name}: Evidence path '{piece}' cannot be resolved"
            )
        elif escaped or not any_contained:
            errors.append(
                f"{name}: Evidence path '{piece}' escapes its allowed root"
            )
        elif any(char in piece for char in "*?["):
            errors.append(
                f"{name}: Evidence path '{piece}' matches no files"
            )
        else:
            errors.append(
                f"{name}: Evidence path '{piece}' does not exist under its allowed root"
            )
    return errors
