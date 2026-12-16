#!/usr/bin/env python3
"""Check active documentation links, script paths, root sizes and snapshot metrics."""

import re
import sys
from functools import cache
from html import unescape
from pathlib import Path
from unicodedata import category
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
ROOT_BUDGETS = {
    "AGENTS.md": 6000,
    "CLAUDE.md": 6000,
    "CONTEXT-MAP.md": 8000,
    "REVIEW.md": 8000,
}
APP_DOCS = ("AGENTS.md", "CLAUDE.md", "README.md", "REVIEW.md")
LINK = re.compile(r"(?<!\\)\]\(\s*(?:<([^>\n]+)>|((?:\\.|[^\s()\\]|\([^()\n]*\))+))")
REFERENCE = re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:\s*(?:<([^>]+)>|(\S+))")
INLINE_CODE = re.compile(r"`+([^`]+)`+")
SCRIPT = re.compile(
    r"(?:[\w.-]+/)*(?:scripts|bin)/[\w./-]+\.(?:sh|py|bash|zsh|ps1|js|mjs|cjs)"
)
SHELL_SCRIPT = re.compile(
    r"(?:^|[\s(;&|])(?:bash|sh|zsh|source|python(?:3(?:\.\d+)?)?|node)\s+"
    r"(?:-(?:[uBIEsSOx]+)\s+)*"
    r"(?:['\"])?((?:[\w.-]+/)*[\w.-]+\.(?:sh|py|bash|zsh|js|mjs|cjs))\b"
)
EXECUTABLE = re.compile(r"(?:^|[\s(;&|])(\./[\w./-]+)")
CHANGE_DIR = re.compile(r"(?:^|[\s(;&|])cd\s+([\w./-]+)\s*(?:&&|;|$)")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
ATX_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+|$)(.*)$")
SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
HEADING_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
HEADING_HTML = re.compile(r"</?[a-zA-Z][^>]*>")
UNDERSCORE_EMPHASIS = re.compile(r"(?<!\w)(_+)(\S(?:.*?\S)?)\1(?!\w)")
SHELL_LANGUAGES = {"bash", "sh", "shell", "zsh"}
# Exact counts and percentages in prose are stale as soon as the suite changes.
# Thresholds ("requires 87.5% coverage", "gate >= 90%") state a rule, not a
# snapshot, and stay allowed. Suite-scale counts (3+ digits) and qualified
# counts are snapshots; singular "test" in "27 test scenarios" is not a count.
SNAPSHOT_TEST_COUNT = re.compile(
    r"\b\d[\d,]{2,}(?<!,)\+?\s+tests\b"
    r"|\b(?:current(?:ly)?|today|now|as\s+of)\b[^\n]{0,80}"
    r"\b\d[\d,]*(?<!,)\+?\s+tests\b",
    re.IGNORECASE,
)
SNAPSHOT_COVERAGE_AFTER = re.compile(
    r"\b(\d+(?:\.\d+)?)%\s+(?:branch\s+)?coverage\b", re.IGNORECASE
)
SNAPSHOT_COVERAGE_BEFORE = re.compile(
    r"\bcoverage\b[^\n]{0,40}?\b(\d+(?:\.\d+)?)%", re.IGNORECASE
)
RULE_MARKER = re.compile(
    r"\b(?:require[sd]?|threshold|gate|minimum|min|at\s+least|at\s+most|"
    r"target|must)\b|>=|<=|≥|≤",
    re.IGNORECASE,
)
SNAPSHOT_QUALIFIER = re.compile(
    r"\b(?:current(?:ly)?|today|now|as\s+of)\b|^\s*(?:coverage|tests?|suite)\s*:",
    re.IGNORECASE,
)
LABELED_COVERAGE = re.compile(r"\bcoverage\s*(?:is|:|=)", re.IGNORECASE)
BOUNDARY_HEADING = re.compile(r"^#{2,6}\s+Context Boundary\s*$")


def active_docs():
    yield from (ROOT / path for path in ROOT_BUDGETS)
    for pattern in (
        "docs/agents/*.md",
        "docs/agents/templates/README.md",
        "docs/arch/*.md",
    ):
        yield from sorted(ROOT.glob(pattern))
    for app in ("backend", "baas"):
        for name in APP_DOCS:
            path = ROOT / "apps" / app / name
            if path.is_file():
                yield path


def declares_boundary(text):
    """Return whether a real (non-fenced) Context Boundary heading exists."""
    fence = ""
    for line in text.splitlines():
        marker = FENCE.match(line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if not fence and BOUNDARY_HEADING.match(line):
            return True
    return False


def boundary_docs():
    """Yield module READMEs that declare an agent-facing Context Boundary."""
    for app in ("backend", "baas"):
        root = ROOT / "apps" / app
        if not root.is_dir():
            continue
        for doc in sorted(root.rglob("README.md")):
            if ".venv" in doc.parts or "node_modules" in doc.parts:
                continue
            try:
                text = doc.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if declares_boundary(text):
                yield doc


def threshold_states_rule(line, match):
    """A rule marker makes the metric a gate unless a snapshot qualifier wins."""
    if SNAPSHOT_QUALIFIER.search(line[: match.start()]) or SNAPSHOT_QUALIFIER.search(
        match.group(0)
    ):
        return False
    return bool(RULE_MARKER.search(line[: match.end()]))


def is_snapshot_coverage(line):
    """A percentage is a snapshot if precise or explicitly qualified."""
    matches = list(SNAPSHOT_COVERAGE_AFTER.finditer(line))
    matches += list(SNAPSHOT_COVERAGE_BEFORE.finditer(line))
    for match in matches:
        if threshold_states_rule(line, match):
            continue
        if (
            "." in match[1]
            or SNAPSHOT_QUALIFIER.search(line)
            or LABELED_COVERAGE.search(line)
        ):
            return True
    return False


def snapshot_metrics(doc):
    """Yield exact test or coverage snapshots, which drift away from CI."""
    fence = ""
    for number, line in enumerate(
        doc.read_text(encoding="utf-8").splitlines(), 1
    ):
        marker = FENCE.match(line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if fence:
            continue
        counts = SNAPSHOT_TEST_COUNT.finditer(line)
        if any(not threshold_states_rule(line, match) for match in counts) or (
            is_snapshot_coverage(line)
        ):
            yield (
                number,
                "volatile snapshot metric; read test counts and coverage from CI",
            )


def local_link(target):
    target = re.sub(r"\\([()])", r"\1", target)
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.path.startswith("/"):
        return None
    return unquote(parsed.path), unquote(parsed.fragment)


def heading_slug(heading: str) -> str:
    heading = HEADING_LINK.sub(r"\1", heading)
    parts = INLINE_CODE.split(heading)
    for index in range(0, len(parts), 2):
        prose = HEADING_HTML.sub("", parts[index])
        prose = UNDERSCORE_EMPHASIS.sub(r"\2", prose)
        parts[index] = unescape(prose)
    return "".join(
        "-" if char == " " else char
        for char in "".join(parts).strip().lower()
        if char in " -_" or category(char)[0] in "LMN"
    )


@cache
def heading_anchors(doc: Path) -> set[str]:
    anchors: set[str] = set()
    fence = ""
    previous = ""
    for line in doc.read_text(encoding="utf-8").splitlines():
        marker = FENCE.match(line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            previous = ""
            continue
        if fence:
            continue

        atx = ATX_HEADING.match(line)
        if atx:
            heading = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", atx[1])
        elif previous and SETEXT_UNDERLINE.fullmatch(line):
            heading = previous
        else:
            previous = line.strip() if not line.startswith(("    ", "\t")) else ""
            continue

        previous = ""
        slug = heading_slug(heading)
        anchor = slug
        suffix = 1
        while anchor in anchors:
            anchor = f"{slug}-{suffix}"
            suffix += 1
        anchors.add(anchor)
    return anchors


def command_paths(line, directory, in_shell, check_bare_paths):
    if in_shell:
        for match in CHANGE_DIR.finditer(line):
            yield match[1], directory, True
            directory = directory / match[1]
        for match in SHELL_SCRIPT.finditer(line):
            yield match[1], directory, False
        interpreted = {match[1] for match in SHELL_SCRIPT.finditer(line)}
        for match in EXECUTABLE.finditer(line):
            if match[1] not in interpreted:
                yield match[1], directory, False
    else:
        for code in INLINE_CODE.findall(line):
            if check_bare_paths and (
                SCRIPT.fullmatch(code) or EXECUTABLE.fullmatch(code)
            ):
                yield code, directory, False
            for match in SHELL_SCRIPT.finditer(code):
                yield match[1], directory, False


def check_doc(doc):
    fence = ""
    shell = False
    directory = ROOT
    for number, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
        marker = FENCE.match(line)
        if marker:
            if not fence:
                fence = marker[1]
                shell = marker[2].strip() in SHELL_LANGUAGES
                directory = ROOT
                continue
            if marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
                shell = False
                continue
        if not fence:
            prose = INLINE_CODE.sub("", line)
            reference = REFERENCE.match(prose)
            for match in [*LINK.finditer(prose), *([reference] if reference else [])]:
                link = local_link(match[1] or match[2])
                if link is None:
                    continue
                target, anchor = link
                destination = (doc.parent / target).resolve() if target else doc
                if not destination.exists():
                    yield number, f"missing relative link: {target}"
                elif (
                    anchor
                    and destination.suffix.lower() == ".md"
                    and destination.is_file()
                    and anchor not in heading_anchors(destination)
                ):
                    yield number, f"missing Markdown anchor: {target}#{anchor}"
        if (not fence or shell) and not line.lstrip().startswith("#"):
            for target, base, is_dir in command_paths(
                line, directory, shell, not doc.name.startswith("arch-diagnosis-")
            ):
                candidates = (base / target, doc.parent / target, ROOT / target)
                if not any(
                    path.is_dir() if is_dir else path.is_file() for path in candidates
                ):
                    yield (
                        number,
                        f"missing {'directory' if is_dir else 'script'}: {target}",
                    )
            if shell:
                change_dir = CHANGE_DIR.search(line)
                if change_dir and not line.lstrip().startswith("("):
                    directory /= change_dir[1]


def main():
    errors = []
    docs = list(active_docs())
    active = set(docs)
    boundary = [doc for doc in boundary_docs() if doc not in active]
    for doc in docs:
        name = doc.relative_to(ROOT).as_posix()
        if not doc.is_file():
            errors.append(f"{name}: required document is missing")
            continue
        budget = ROOT_BUDGETS.get(name)
        if budget is not None and doc.stat().st_size > budget:
            errors.append(
                f"{name}: {doc.stat().st_size} bytes exceeds {budget}-byte budget"
            )
        errors.extend(f"{name}:{line}: {message}" for line, message in check_doc(doc))
        errors.extend(
            f"{name}:{line}: {message}" for line, message in snapshot_metrics(doc)
        )
    for doc in boundary:
        name = doc.relative_to(ROOT).as_posix()
        errors.extend(
            f"{name}:{line}: {message}" for line, message in snapshot_metrics(doc)
        )
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(
        f"Checked {len(docs)} active agent docs (links and anchors, script paths, "
        f"root byte budgets) and {len(boundary)} context-boundary module docs "
        "(snapshot metrics)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
