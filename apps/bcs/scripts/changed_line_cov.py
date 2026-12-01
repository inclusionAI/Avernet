"""Changed-line coverage helpers for BCS coverage reports.

Maps the lines a change adds under apps/bcs (``git diff -U0 <base>``) onto a
cargo-llvm-cov Cobertura report and counts how many of the *instrumentable*
changed lines were hit. A changed line counts only when the report lists it
(blank lines, comments and code not compiled into the measured binary are not
instrumentable and are left out of the denominator), matching the unit-test
gate in cov_gate.py.

Changed Rust files that the report does not list at all are classified rather
than silently dropped, so a reader can tell "not applicable" from "not run":

  excluded  - matches the report's --ignore-filename-regex (outside the scope
              the report measures, e.g. tool crates the E2E stack never runs)
  skipped   - matches an extra changed-line-only exclusion (in-memory repo
              implementations verified to be unreachable in the SQLite E2E stack);
              applied even when the report lists the file, but only while the
              report shows no hits in it: any hit proves the file is reachable,
              so it is counted again and listed under skip_overridden
  test_code - test-only sources (tests/, benches/, examples/, *_tests.rs)
  unmapped  - any other Rust source missing from the report

Within measured files, lines whose enclosing item is gated to test code by
``#[cfg(test)]`` or a cfg mentioning a `test` feature (e.g.
``#[cfg(any(test, feature = "test-utils"))]``) are classified like
``test_code`` files: they may be compiled into instrumented builds, but the
production E2E stack never executes them, so they are excluded from the
changed-line denominator. This is the item-level form of the ``*_tests.rs``
convention above; plain production lines are always counted.
"""

import os
import re
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

BCS_PREFIX = "apps/bcs/"
_HUNK = re.compile(r"\+(\d+)(?:,(\d+))?")
_TEST_PATH = re.compile(r"(^|/)(tests|benches|examples)/|_tests?\.rs$")
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_CFG_ATTR = re.compile(r"^\s*#\[\s*cfg\s*\((?P<body>[^\]]*)\]\s*$")
_ATTR_ANY = re.compile(r"^\s*#\[")
_ITEM_START = re.compile(
    r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:crate\s+|async\s+|unsafe\s+|extern\s+|"
    r"const\s+|static\s+|fn\s+|struct\s+|enum\s+|impl\s*|trait\s+|mod\s+|use\s+|type\s+)"
)


def _scrub_strings(text):
    """Blank out string/char literals and comments so brace counting is safe.

    Output keeps EXACTLY the same newlines as the input (literals/comments are
    replaced by spaces) so 1-based line numbers stay aligned with the source.
    """
    out = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if text.startswith("//", i):
            end = text.find("\n", i)
            if end < 0:
                break
            out.append(" " * (end - i))
            i = end  # newline is emitted by the generic branch below
        elif text.startswith("/*", i):
            end = text.find("*/", i)
            end = len(text) - 2 if end < 0 else end
            out.append("".join(
                c if c == "\n" else " " for c in text[i:end + 2]))
            i = end + 2
        elif ch == 'r' and i + 1 < n and text[i + 1] == '#':
            # raw string r#"..."# or r##"..."## (only these two depths used here)
            hashes = 2 if text.startswith('r##"', i) else 1
            opener = 'r' + '#' * hashes + '"'
            if text.startswith(opener, i):
                closer = '"' + '#' * hashes
                end = text.find(closer, i + len(opener))
                end = len(text) - 1 if end < 0 else end
                out.append("".join(
                    c if c == "\n" else " " for c in text[i:end + 1]))
                i = end + 1
            else:
                out.append(ch)
                i += 1
        elif ch == '"':
            j = i + 1
            while j < n and (text[j] != '"' or text[j - 1] == "\\"):
                j += 1
            end = min(j + 1, n)  # include the closing quote
            out.append("".join(
                c if c == "\n" else " " for c in text[i:end]))
            i = end
        elif ch == "'":
            # Rust char literal ('x', '\n') vs lifetime ('static): only a
            # short quoted token counts as a literal.
            match = re.match(r"'(\\.|[^\\'])'", text[i:i + 8])
            if match:
                end = i + match.end()
                out.append("".join(
                    c if c == "\n" else " " for c in text[i:end]))
                i = end
            else:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _is_test_cfg_attribute(line):
    match = _CFG_ATTR.match(line)
    if not match:
        return False
    body = match.group("body")
    if body.strip().startswith("not"):
        return False
    return re.search(r"\btest\b", body) is not None


def cfg_test_lines(source_text):
    """Line numbers (1-based) inside items gated to test-only compilation.

    An item is gated when a ``#[cfg(...)]`` attribute whose body mentions a
    `test` token (e.g. ``cfg(test)`` or ``cfg(any(test, feature = "test-utils"))``)
    directly precedes it (other attributes/doc comments may sit between). The
    item's body is found by brace balancing over a string-scrubbed copy of the
    source; declaration-style items (``const``/``use``/``type``…) end at their
    ``;``. The gating attribute line itself is included so changed lines there
    are excluded together with the item.
    """
    lines = source_text.splitlines()
    scrubbed = _scrub_strings(source_text).splitlines()
    gated = set()
    index = 0
    pending_attr = None
    while index < len(lines):
        line = lines[index]
        if pending_attr is None and _is_test_cfg_attribute(line):
            pending_attr = index
            index += 1
            continue
        if pending_attr is not None:
            stripped = line.strip()
            if not stripped or _ATTR_ANY.match(line) or stripped.startswith(("///", "//!")):
                index += 1
                continue
            if not _ITEM_START.match(line):
                pending_attr = None  # attribute applied to a non-item; ignore it
                continue
            start = index
            depth = 0
            seen_open = False
            end = start
            while end < len(scrubbed):
                depth += scrubbed[end].count("{") - scrubbed[end].count("}")
                if "{" in scrubbed[end]:
                    seen_open = True
                if seen_open:
                    if depth == 0:
                        break
                elif depth == 0 and scrubbed[end].rstrip().endswith(";"):
                    break
                end += 1
            last = min(end, len(lines) - 1)
            gated.update(range(pending_attr + 1, last + 2))
            pending_attr = None
            index = end + 1
            continue
        index += 1
    return gated


def _decode_git_path(token):
    """Decode a path from a ``+++`` header: C-quoted, or raw with a trailing TAB."""
    if not (len(token) >= 2 and token.startswith('"') and token.endswith('"')):
        # Git appends a TAB to unquoted header paths that contain spaces.
        return token.rstrip("\t")
    body, out, i = token[1:-1], bytearray(), 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 == len(body):
            out += ch.encode("utf-8")
            i += 1
        elif body[i + 1] in "01234567":
            out.append(int(body[i + 1:i + 4], 8))  # octal byte of a UTF-8 sequence
            i += 4
        else:
            out.append(_C_ESCAPES.get(body[i + 1], ord(body[i + 1])))
            i += 2
    return out.decode("utf-8", errors="surrogateescape")


@dataclass
class FileResult:
    path: str
    changed: int
    instrumentable: int
    covered: int


@dataclass
class ChangedLineResult:
    files: list = field(default_factory=list)  # FileResult, measured files only
    excluded: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    skip_overridden: list = field(default_factory=list)
    test_code: list = field(default_factory=list)
    test_cfg: list = field(default_factory=list)  # "path (N lines)" of cfg-gated items
    unmapped: list = field(default_factory=list)

    @property
    def instrumentable(self):
        return sum(f.instrumentable for f in self.files)

    @property
    def covered(self):
        return sum(f.covered for f in self.files)

    @property
    def rate(self):
        total = self.instrumentable
        return (self.covered / total * 100.0) if total else None

    def to_dict(self):
        return {
            "instrumentable_changed_lines": self.instrumentable,
            "covered_changed_lines": self.covered,
            "rate": self.rate,
            "files": [
                {
                    "path": f.path,
                    "changed": f.changed,
                    "instrumentable": f.instrumentable,
                    "covered": f.covered,
                }
                for f in sorted(self.files, key=lambda f: f.path)
            ],
            "excluded_files": sorted(self.excluded),
            "skipped_files": sorted(self.skipped),
            "skip_overridden_files": sorted(self.skip_overridden),
            "test_files": sorted(self.test_code),
            "test_cfg_items": sorted(self.test_cfg),
            "unmapped_files": sorted(self.unmapped),
        }


def parse_diff(diff_text):
    """Return {path relative to apps/bcs: set(added line numbers)}."""
    changed = {}
    current = None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = _decode_git_path(line[4:])
            if target.startswith("b/") and target[2:].startswith(BCS_PREFIX):
                current = target[2 + len(BCS_PREFIX):]
            else:
                current = None  # /dev/null (deletion) or outside apps/bcs
            continue
        if current is None or not line.startswith("@@ "):
            continue
        match = _HUNK.search(line)
        if not match:
            continue
        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) is not None else 1
        if count:
            changed.setdefault(current, set()).update(range(start, start + count))
    return changed


def git_changed_lines(repo_root, base_ref):
    diff = subprocess.run(
        ["git", "-C", repo_root, "diff", "--no-renames", "-U0", base_ref, "--", "apps/bcs"],
        check=True, capture_output=True, text=True, encoding="utf-8", errors="surrogateescape",
    ).stdout
    return parse_diff(diff)


def _normalize(filename, sources, bcs_dir):
    """Map a Cobertura filename to a path relative to apps/bcs."""
    candidates = [filename] if os.path.isabs(filename) else (
        [os.path.join(s, filename) for s in sources] + [filename])
    bcs_abs = os.path.abspath(bcs_dir) if bcs_dir else None
    rel = filename
    for candidate in candidates:
        if bcs_abs and os.path.isabs(candidate):
            under = os.path.relpath(os.path.normpath(candidate), bcs_abs)
            if not under.startswith(".."):
                rel = under
                break
    rel = rel.replace(os.sep, "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel.removeprefix(BCS_PREFIX)


def load_cobertura(path, bcs_dir=None):
    """Return {path relative to apps/bcs: {line number: hits}}."""
    root = ET.parse(path).getroot()
    sources = [s.text.strip() for s in root.iter("source") if s.text and s.text.strip()]
    coverage = {}
    for cls in root.iter("class"):
        filename = cls.get("filename")
        if not filename:
            continue
        lines = coverage.setdefault(_normalize(filename, sources, bcs_dir), {})
        for line in cls.iter("line"):
            number, hits = line.get("number"), line.get("hits")
            try:
                n, h = int(number), int(hits)
            except (TypeError, ValueError):
                continue
            lines[n] = max(lines.get(n, 0), h)
    return coverage


def measure(changed, coverage, ignore_regex=None, skip_regex=None, repo_root=None):
    ignore = re.compile(ignore_regex) if ignore_regex else None
    skip = re.compile(skip_regex) if skip_regex else None
    result = ChangedLineResult()
    for path, lines in sorted(changed.items()):
        hits = coverage.get(path)
        if skip and path.endswith(".rs") and skip.search(path) and not _TEST_PATH.search(path):
            if not any(h > 0 for h in (hits or {}).values()):
                result.skipped.append(path)  # in the report, but never executed
                continue
            result.skip_overridden.append(path)  # executed after all: count it
        if hits is None:
            if not path.endswith(".rs"):
                continue  # configs, docs, scripts: not part of a Rust report
            if ignore and ignore.search(path):
                result.excluded.append(path)
            elif _TEST_PATH.search(path):
                result.test_code.append(path)
            else:
                result.unmapped.append(path)
            continue
        instrumentable = [n for n in lines if n in hits]
        if repo_root and instrumentable and path.endswith(".rs"):
            try:
                with open(os.path.join(repo_root, BCS_PREFIX, path), encoding="utf-8") as handle:
                    gated = cfg_test_lines(handle.read())
            except OSError:
                gated = set()
            instrumentable = [n for n in instrumentable if n not in gated]
            removed = len([n for n in lines if n in hits and n in gated])
            if removed:
                result.test_cfg.append(f"{path} ({removed} lines)")
        result.files.append(FileResult(
            path=path,
            changed=len(lines),
            instrumentable=len(instrumentable),
            covered=sum(1 for n in instrumentable if hits[n] > 0),
        ))
    return result
