"""Segment-aware task scopes, separate from legacy fnmatch and Genome prefixes."""

import fnmatch
from functools import lru_cache


@lru_cache(maxsize=2048)
def _tokens(pattern: str) -> tuple[str, ...]:
    parts = tuple(pattern.split("/"))
    if (
        len(parts) > 64
        or any(not p or p.startswith(".") or ("**" in p and p != "**") for p in parts)
        or any(c in "\\:[]?" or ord(c) < 32 or ord(c) == 127 for c in pattern)
    ):
        return ()
    return parts


def valid_pattern(pattern: str) -> bool:
    return isinstance(pattern, str) and 0 < len(pattern) <= 512 and bool(_tokens(pattern))


def matches(pattern: str, path: str) -> bool:
    """A complete ** consumes zero or more segments. * stays inside one segment."""
    if not valid_pattern(pattern):
        return False
    parts = path.split("/")
    if any(not p or p.startswith(".") or "\\" in p for p in parts):
        return False
    tokens = _tokens(pattern)
    i = j = 0
    resume = None
    while j < len(parts):
        if i < len(tokens) and tokens[i] == "**":
            i += 1
            resume, start = i, j
        elif i < len(tokens) and fnmatch.fnmatchcase(parts[j], tokens[i]):
            i += 1
            j += 1
        elif resume is not None:
            start += 1
            i, j = resume, start
        else:
            return False
    return all(token == "**" for token in tokens[i:])
