#!/usr/bin/env python3
"""Enforce the structural rules that Backend and BaaS ADRs share.

The app ADR READMEs describe a fixed filename pattern, seven ordered sections,
a status and applies-to vocabulary, a 120-line limit, Evidence paths that
exist in the checkout, a curated index and the next available number. Those
facts are derived from the ADR files, so this gate compares them with the
filesystem instead of relying on reviewers to notice drift.
"""

import importlib.util
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def _load_adr_evidence():
    path = Path(__file__).with_name("adr_evidence.py")
    spec = importlib.util.spec_from_file_location("adr_evidence", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ADR_EVIDENCE = _load_adr_evidence()
fence_mask = ADR_EVIDENCE.fence_mask
check_evidence = ADR_EVIDENCE.check_evidence


ADR_APPS = ("backend", "baas")
FILENAME = re.compile(r"^(\d{4})-[a-z0-9]+(?:-[a-z0-9]+)*\.md$")
TITLE = re.compile(r"^# ADR-(\d{4}): \S")
STATUS = re.compile(r"^(?:accepted|proposed|rejected|superseded\b.*)$")
APPLIES = re.compile(r"^(?:all|enterprise|community)$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SECTIONS = ("Status", "Date", "Applies to", "Context", "Decision", "Consequences", "Evidence")
MAX_LINES = 120
TABLE_COLUMNS = ["Number", "Title", "Status", "Applies to", "Summary"]
ROW_NUMBER = re.compile(r"^\[(\d{4})\]\(\s*(?:<([^>\n]+)>|([^)\s]+))\s*\)$")
STATUS_WORD = re.compile(r"^([a-z]+)\b")
NEXT_NUMBER = re.compile(
    r"next number(?:\s+is)?\s*:?\s*\**\s*(\d{4})", re.IGNORECASE
)
MD_LINK = re.compile(
    r"(?<!\\)\]\(\s*(?:<([^>\n]+)>|((?:\\.|[^\s()\\]|\([^()\n]*\))+))"
)
INLINE_CODE = ADR_EVIDENCE.INLINE_CODE
SEPARATOR_CELL = re.compile(r"^:?-{3,}:?$")


def iter_unfenced_lines(lines):
    mask = fence_mask(lines)
    for index, line in enumerate(lines):
        if not mask[index]:
            yield index + 1, line


def heading_lines(lines):
    mask = fence_mask(lines)
    return [
        (index, line)
        for index, line in enumerate(lines)
        if not mask[index] and line.startswith("#")
    ]


def section_body(lines, headings, heading):
    start = next(index for index, text in headings if text == heading)
    following = [
        index for index, text in headings if index > start and text.startswith("## ")
    ]
    return lines[start + 1 : following[0] if following else len(lines)]


def unfenced(body):
    mask = fence_mask(body)
    return "\n".join(
        line for index, line in enumerate(body) if not mask[index]
    )


def first_value(body):
    return next((line.strip() for line in body if line.strip()), "")


def adr_metadata(lines):
    headings = heading_lines(lines)
    values = []
    for heading in ("## Status", "## Applies to"):
        try:
            values.append(first_value(section_body(lines, headings, heading)))
        except StopIteration:
            values.append("")
    return values


def split_table_row(line):
    text = line.strip()
    if len(text) < 2 or not (text.startswith("|") and text.endswith("|")):
        return None
    body = text[1:-1]
    cells = []
    current = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\" and index + 1 < len(body) and body[index + 1] == "|":
            current.append("|")
            index += 2
            continue
        if char == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells


def separator_row(line):
    cells = split_table_row(line)
    return bool(cells) and all(SEPARATOR_CELL.match(cell) for cell in cells)


def index_rows(lines):
    fenced = fence_mask(lines)
    for index, line in enumerate(lines):
        if fenced[index] or split_table_row(line) != TABLE_COLUMNS:
            continue
        separator_index = index + 1
        if (
            separator_index >= len(lines)
            or fenced[separator_index]
            or not separator_row(lines[separator_index])
        ):
            return None, "index table is missing its separator row"
        rows = []
        for row_index in range(index + 2, len(lines)):
            if fenced[row_index]:
                break
            cells = split_table_row(lines[row_index])
            if cells is None:
                break
            rows.append((row_index + 1, cells))
        return rows, None
    return None, None


def relative_target(raw):
    value = re.sub(r"\\([()])", r"\1", raw.strip())
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or parsed.path.startswith("/"):
        return None
    path = unquote(parsed.path)
    return path or None


def link_targets(text):
    targets = []
    for match in MD_LINK.finditer(text):
        raw = match.group(1) or match.group(2)
        target = relative_target(raw)
        if target:
            targets.append(Path(target).name)
    return sorted(targets)


def status_word(value):
    match = STATUS_WORD.match(value.strip())
    return match.group(1) if match else ""


def normalized_status(value):
    return " ".join(value.split())


def strip_inline_code(line):
    return INLINE_CODE.sub(lambda match: " " * len(match.group(0)), line)


def next_number_claims(lines):
    text = "\n".join(
        strip_inline_code(line) for _, line in iter_unfenced_lines(lines)
    )
    return NEXT_NUMBER.findall(text)


def collision_text(lines):
    blocks = []
    current = []
    for _, line in iter_unfenced_lines(lines):
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    hits = []
    for block in blocks:
        if any(
            "number collision" in strip_inline_code(line).lower()
            for line in block
        ):
            hits.extend(block)
    return "\n".join(hits)


def check_readme_links(readme, text):
    errors = []
    name = readme.relative_to(ROOT).as_posix()
    lines = text.splitlines()
    for number, line in iter_unfenced_lines(lines):
        for match in MD_LINK.finditer(strip_inline_code(line)):
            raw = match.group(1) or match.group(2)
            target = relative_target(raw)
            if not target:
                continue
            if not (readme.parent / target).resolve().exists():
                errors.append(f"{name}:{number}: missing relative link: {raw}")
    return errors


def check_readme(readme, entries):
    errors = []
    name = readme.relative_to(ROOT).as_posix()
    text = readme.read_text(encoding="utf-8")
    lines = text.splitlines()
    errors.extend(check_readme_links(readme, text))

    numbers = [meta["number"] for meta in entries.values() if meta["number"] is not None]
    if numbers:
        expected = max(numbers) + 1
        claims = next_number_claims(lines)
        if not claims:
            errors.append(
                f"{name}: README must state Next number: {expected:04d}"
            )
        for claim in claims:
            if int(claim) != expected:
                errors.append(
                    f"{name}: next number is {claim}, expected {expected:04d}"
                )

    rows, table_error = index_rows(lines)
    if table_error:
        errors.append(f"{name}: {table_error}")
    if rows is None:
        if entries and not table_error:
            errors.append(
                f"{name}: missing index table with columns "
                f"{', '.join(TABLE_COLUMNS)}"
            )
    else:
        listed = set()
        for line_no, cells in rows:
            if len(cells) != len(TABLE_COLUMNS):
                errors.append(
                    f"{name}:{line_no}: index row must have "
                    f"{len(TABLE_COLUMNS)} columns"
                )
                if cells:
                    match = ROW_NUMBER.match(cells[0])
                    if match:
                        target = relative_target(match.group(2) or match.group(3))
                        if target:
                            listed.add(Path(target).name)
                continue
            number_cell, _, status_cell, applies_cell, _ = cells
            match = ROW_NUMBER.match(number_cell)
            if not match:
                errors.append(
                    f"{name}:{line_no}: number cell must be "
                    "[NNNN](NNNN-kebab-title.md)"
                )
                continue
            claimed = match.group(1)
            raw_target = match.group(2) or match.group(3)
            target_rel = relative_target(raw_target)
            if target_rel is None:
                errors.append(
                    f"{name}:{line_no}: index row must link a local ADR "
                    f"file: {raw_target}"
                )
                continue
            resolved = (readme.parent / target_rel).resolve()
            if resolved.parent != readme.parent.resolve():
                errors.append(
                    f"{name}:{line_no}: index row link escapes the ADR "
                    f"directory: {raw_target}"
                )
                continue
            target = resolved.name
            meta = entries.get(target)
            if meta is None:
                errors.append(
                    f"{name}:{line_no}: links missing ADR file: {raw_target}"
                )
                continue
            if target in listed:
                errors.append(f"{name}:{line_no}: duplicate index row for {target}")
            listed.add(target)
            if claimed != target[:4]:
                errors.append(
                    f"{name}:{line_no}: row number {claimed} does not match "
                    f"filename {target}"
                )
            row_status = normalized_status(status_cell)
            adr_status = normalized_status(meta["status"])
            row_word = status_word(row_status)
            adr_word = status_word(adr_status)
            if row_word != adr_word:
                errors.append(
                    f"{name}:{line_no}: status '{status_cell}' does not match "
                    f"ADR status '{meta['status']}'"
                )
            elif row_word == "superseded":
                row_links = link_targets(row_status)
                adr_links = link_targets(adr_status)
                if row_links and adr_links:
                    if row_links != adr_links:
                        errors.append(
                            f"{name}:{line_no}: superseded link in README does "
                            "not match ADR status link"
                        )
                elif row_status != adr_status:
                    errors.append(
                        f"{name}:{line_no}: status '{status_cell}' does not match "
                        f"ADR status '{meta['status']}'"
                    )
            elif row_status != adr_status:
                errors.append(
                    f"{name}:{line_no}: status '{status_cell}' does not match "
                    f"ADR status '{meta['status']}'"
                )
            if applies_cell.strip() != meta["applies"]:
                errors.append(
                    f"{name}:{line_no}: applies-to '{applies_cell}' does not "
                    f"match ADR applies-to '{meta['applies']}'"
                )
        for filename in sorted(entries):
            if filename not in listed:
                errors.append(f"{name}: missing index row for {filename}")

    duplicate_numbers = {}
    for filename, meta in entries.items():
        if meta["number"] is not None:
            duplicate_numbers.setdefault(meta["number"], []).append(filename)
    duplicates = {
        number: sorted(files)
        for number, files in duplicate_numbers.items()
        if len(files) > 1
    }
    if duplicates:
        collision = collision_text(lines)
        if not collision:
            errors.append(
                f"{name}: duplicate ADR numbers need a Number collision note"
            )
        else:
            for number, files in sorted(duplicates.items()):
                for filename in files:
                    if not re.search(
                        r"(?<![\w.-])" + re.escape(filename) + r"(?![\w.-])",
                        collision,
                    ):
                        errors.append(
                            f"{name}: Number collision note does not mention "
                            f"{filename}"
                        )
    return errors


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

    errors.extend(
        check_evidence(
            path.parents[2],
            name,
            section_body(lines, headings, "## Evidence"),
        )
    )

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
        entries = {}
        for path in sorted(adr_dir.glob("*.md")):
            if path.name == "README.md":
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            checked += 1
            errors.extend(check_adr(path, lines))
            filename = FILENAME.match(path.name)
            if not filename:
                continue
            status, applies = adr_metadata(lines)
            number = int(filename.group(1))
            entries[path.name] = {
                "number": number,
                "status": status,
                "applies": applies,
            }
            numbers.append(number)
        readme = adr_dir / "README.md"
        if readme.is_file():
            errors.extend(check_readme(readme, entries))
        else:
            errors.append(
                f"{readme.relative_to(ROOT).as_posix()}: missing ADR README index"
            )
        if numbers:
            next_numbers.append(f"{app} next {max(numbers) + 1:04d}")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    suffix = f"; {', '.join(next_numbers)}" if next_numbers else ""
    print(
        "Checked "
        f"{checked} ADRs (filename, sections, vocabulary, size, evidence paths, "
        "README index)"
        f"{suffix}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
