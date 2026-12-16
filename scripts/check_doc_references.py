#!/usr/bin/env python3
"""Check app example paths and app-local navigation index completeness.

App READMEs and test guides contain runnable examples that name repository
paths, and each app-local flow/diagnostic directory is indexed by its README.
Both are derived from the filesystem, so this gate compares them with the tree
instead of relying on readers to notice drift.

Example paths resolve from the app root first and the repository root second;
examples in the test guides mix app-relative commands and repository-root
commands. External URLs, absolute paths and non-path prose are ignored.
Intentional placeholders should not be written as path-shaped code spans; there
is deliberately no exemption file for only four scanned documents.
"""

import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
# Keep the audit scope to Backend and BaaS; other apps have their own owners.
APPS = ("backend", "baas")
EXAMPLE_DOCS = ("README.md", "tests/README.md")
INDEXED_DIRS = ("docs/flows", "docs/diagnostics")
EXAMPLE_PATH_RE = re.compile(
    r"(?<![\w/.-])(?:\./)?"
    r"((?:tests|src|scripts|justfiles|docs|singlebox|apps)/"
    r"[A-Za-z0-9_./-]+\.(?:py|md|json|ya?ml|sh|just|ini))"
    r"(?![\w.-])"
    r"(?:::[A-Za-z0-9_:.-]+)?"
)
LINK = re.compile(
    r"(?<!\\)\]\(\s*(?:<([^>\n]+)>|((?:\\.|[^\s()\\]|\([^()\n]*\))+))"
)
REFERENCE = re.compile(
    r"^ {0,3}\[(?!\^)[^\]]+\]:\s*(?:<([^>]+)>|(\S+))"
)
HREF = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")


def iter_lines(doc):
    """Yield (line_number, line) for every line in the document."""
    for number, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
        yield number, line


def iter_links(doc):
    """Yield local link targets from lines outside fenced code blocks."""
    fence = ""
    for _, line in iter_lines(doc):
        marker = FENCE.match(line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if fence:
            continue
        for match in LINK.finditer(line):
            yield match[1] if match[1] is not None else match[2]
        reference = REFERENCE.match(line)
        if reference:
            yield reference[1] if reference[1] is not None else reference[2]
        for match in HREF.finditer(line):
            yield match[1]


def check_examples(app_dir):
    errors = []
    checked = 0
    for name in EXAMPLE_DOCS:
        doc = app_dir / name
        if not doc.is_file():
            continue
        for number, line in iter_lines(doc):
            for match in EXAMPLE_PATH_RE.finditer(line):
                token = match[1]
                checked += 1
                if (app_dir / token).exists() or (ROOT / token).exists():
                    continue
                errors.append(
                    f"{doc.relative_to(ROOT)}:{number}: example path does not exist: {token}"
                )
    return errors, checked


def check_index(app_dir, subdir):
    errors = []
    index_dir = app_dir / subdir
    if not index_dir.is_dir():
        return [f"{index_dir.relative_to(ROOT)}: required navigation directory is missing"]
    readme = index_dir / "README.md"
    if not readme.is_file():
        return [f"{readme.relative_to(ROOT)}: navigation index README is missing"]

    linked = set()
    for target in iter_links(readme):
        target = re.sub(r"\\([()])", r"\1", target)
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or parsed.path.startswith("/"):
            continue
        path = unquote(parsed.path)
        if path:
            linked.add((readme.parent / path).resolve())

    for page in sorted(index_dir.glob("*.md")):
        if page.name == "README.md":
            continue
        if page.resolve() not in linked:
            errors.append(
                f"{readme.relative_to(ROOT)}: does not link {page.name}; "
                "add it to this navigation index"
            )
    return errors


def main():
    errors = []
    example_paths = 0
    indexes = 0
    for app in APPS:
        app_dir = ROOT / "apps" / app
        if not app_dir.is_dir():
            errors.append(f"apps/{app}: app directory is missing")
            continue
        app_errors, checked = check_examples(app_dir)
        errors.extend(app_errors)
        example_paths += checked
        for subdir in INDEXED_DIRS:
            indexes += 1
            errors.extend(check_index(app_dir, subdir))

    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(
        f"Checked {indexes} app navigation indexes and "
        f"{example_paths} documented example paths."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
