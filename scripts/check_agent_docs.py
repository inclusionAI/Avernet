#!/usr/bin/env python3
"""Check active documentation links, local script paths and root file sizes."""

import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
ROOT_BUDGETS = {"AGENTS.md": 6000, "CLAUDE.md": 6000, "CONTEXT-MAP.md": 8000}
APP_DOCS = ("AGENTS.md", "CLAUDE.md", "README.md")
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
SHELL_LANGUAGES = {"bash", "sh", "shell", "zsh"}


def active_docs():
    yield from (ROOT / path for path in ROOT_BUDGETS)
    yield from sorted((ROOT / "docs/arch").glob("*.md"))
    for app in ("backend", "baas"):
        for name in APP_DOCS:
            path = ROOT / "apps" / app / name
            if path.is_file():
                yield path


def local_link(target):
    target = re.sub(r"\\([()])", r"\1", target)
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith("/"):
        return None
    return unquote(parsed.path)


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
                target = local_link(match[1] or match[2])
                if target and not (doc.parent / target).exists():
                    yield number, f"missing relative link: {target}"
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
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(
        f"Checked {len(docs)} active agent docs (links, script paths, root byte budgets)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
