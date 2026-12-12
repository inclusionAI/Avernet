#!/usr/bin/env python3
"""Enforce the structural rules that Backend and BaaS ADRs share.

The app ADR READMEs describe a fixed filename pattern, seven ordered sections,
a status and applies-to vocabulary, and a 120-line limit. Those facts are
derived from the ADR files, so this gate compares them with the filesystem
instead of relying on reviewers to notice drift.
"""

import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ADR_APPS = ("backend", "baas")
FILENAME = re.compile(r"^(\d{4})-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
TITLE = re.compile(r"^# ADR-(\d{4}): \S")
STATUS = re.compile(r"^(?:accepted|proposed|deprecated|rejected|superseded\b.*)$")
APPLIES = re.compile(r"^(?:all|enterprise|community)$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SECTIONS = ("Status", "Date", "Applies to", "Context", "Decision", "Consequences", "Evidence")
MAX_LINES = 120
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")


def heading_lines(lines):
    headings = []
    fence = ""
    for index, line in enumerate(lines):
        marker = FENCE.match(line)
        if marker:
            token = marker[1]
            if not fence:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = ""
            continue
        if not fence and line.startswith("#"):
            headings.append((index, line))
    return headings


def section_body(lines, headings, heading):
    start = next(index for index, text in headings if text == heading)
    following = [
        index for index, text in headings if index > start and text.startswith("## ")
    ]
    return lines[start + 1 : following[0] if following else len(lines)]


def unfenced(body):
    fence = ""
    kept = []
    for line in body:
        marker = FENCE.match(line)
        if marker:
            token = marker[1]
            if not fence:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = ""
            continue
        if not fence:
            kept.append(line)
    return "\n".join(kept)


def first_value(body):
    return next((line.strip() for line in body if line.strip()), "")


def check_adr(path, lines):
    errors = []
    name = path.relative_to(ROOT).as_posix()

    filename = FILENAME.match(path.name)
    if not filename:
        errors.append(f"{name}: filename must be NNNN-kebab-title.md")

    headings = heading_lines(lines)
    h2 = [text for _, text in headings if text.startswith("## ")]
    positions = []
    for section in SECTIONS:
        heading = f"## {section}"
        count = h2.count(heading)
        if count != 1:
            errors.append(f"{name}: expected exactly one {heading} section, found {count}")
        else:
            positions.append(h2.index(heading))
    if len(positions) == len(SECTIONS) and positions != sorted(positions):
        errors.append(f"{name}: sections must be {', '.join(SECTIONS)} in order")
    if errors:
        return errors

    title = next((text for _, text in headings if text.startswith("# ")), "")
    match = TITLE.match(title)
    if not match:
        errors.append(f"{name}: first heading must be '# ADR-NNNN: <Title>'")
    elif filename and match.group(1) != filename.group(1):
        errors.append(
            f"{name}: heading says ADR-{match.group(1)} but the filename says "
            f"ADR-{filename.group(1)}"
        )

    status = first_value(section_body(lines, headings, "## Status"))
    if not STATUS.match(status):
        errors.append(f"{name}: status '{status}' is outside the ADR vocabulary")

    day = first_value(section_body(lines, headings, "## Date"))
    if not DAY.match(day):
        errors.append(f"{name}: date '{day}' is not YYYY-MM-DD")
    else:
        try:
            date.fromisoformat(day)
        except ValueError:
            errors.append(f"{name}: date '{day}' is not a real calendar date")

    applies = first_value(section_body(lines, headings, "## Applies to"))
    if not APPLIES.match(applies):
        errors.append(
            f"{name}: applies-to '{applies}' must be all, enterprise or community"
        )

    consequences = unfenced(section_body(lines, headings, "## Consequences"))
    for marker in ("**Positive:**", "**Negative:**", "**Risks:**"):
        if marker not in consequences:
            errors.append(f"{name}: Consequences is missing {marker}")

    if len(lines) > MAX_LINES:
        errors.append(f"{name}: {len(lines)} lines exceeds the {MAX_LINES}-line limit")
    return errors


def main():
    errors = []
    checked = 0
    next_numbers = []
    for app in ADR_APPS:
        adr_dir = ROOT / "apps" / app / "docs" / "adr"
        if not adr_dir.is_dir():
            continue
        numbers = []
        for path in sorted(adr_dir.glob("*.md")):
            if path.name == "README.md":
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            checked += 1
            errors.extend(check_adr(path, lines))
            if path.name[:4].isdigit():
                numbers.append(int(path.name[:4]))
        if numbers:
            next_numbers.append(f"{app} next {max(numbers) + 1:04d}")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    suffix = f"; {', '.join(next_numbers)}" if next_numbers else ""
    print(f"Checked {checked} ADRs (filename, sections, vocabulary, size){suffix}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
