"""Build the Bot benchmark POST body from a pinned FastChat data checkout.

No downloads, executable inputs, or publication. Only the specified two files
are read. Review the upstream data terms before publishing the resulting JSON.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REVISION = "587d5cfa1609a43d192cedb8441cac3c17db105d"
QUESTIONS = "119565adbab82227089cefdb44c8d7e2cf04dc0a0ec233634c82e7d4e2a944f7"
REFERENCES = "f957a5bc977badb66885ec970e6cd08527845780313f0995764260e5777b9b3f"


def read_rows(path: Path, expected: str) -> list[dict]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"Expected unmodified FastChat data at {REVISION}")
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def build(questions: Path, references: Path) -> dict:
    answers = {row["question_id"]: row["choices"][0]["turns"] for row in read_rows(references, REFERENCES)}
    cases = []
    for row in read_rows(questions, QUESTIONS):
        qid = row["question_id"]
        cases.append(
            {
                "case_id": str(qid),
                "turns": row["turns"],
                "category": row["category"],
                "reference": answers.pop(qid, []),
            }
        )
    if answers or len(cases) != 80 or any(len(c["turns"]) != 2 for c in cases):
        raise ValueError("Unexpected MT-Bench data")
    return {"name": "mt-bench", "version": REVISION, "cases": cases}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: mt_bench_input.py question.jsonl reference_answer/gpt-4.jsonl")
    print(json.dumps(build(Path(sys.argv[1]), Path(sys.argv[2])), ensure_ascii=False))
