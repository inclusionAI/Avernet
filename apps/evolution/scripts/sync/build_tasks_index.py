#!/usr/bin/env python3
"""Scan ``tasks/*/*/*/task.json`` and emit a lightweight ``tasks-index.json``.

Uses the exact v1 canonical evidence fingerprint algorithm from
``avernet_evolution.core.evolution_strategy.local_v2`` (pure stdlib fallback
when invoked outside the SDK venv).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _fingerprint(task_dir: Path, doc: dict[str, Any]) -> str:
    app, space_id, dima_id = str(doc["app"]), str(doc["space_id"]), str(doc["dima_id"])
    task_key = f"{app}/{space_id}/{dima_id}"
    entries: list[dict[str, Any]] = []

    dima_path = task_dir / "dima.json"
    entries.append(
        {
            "kind": "dima",
            "id": f"{space_id}:{dima_id}",
            "content_sha256": _sha256_file(dima_path) if dima_path.is_file() else None,
            "coverage": {"missing": [] if dima_path.is_file() else ["dima.json"]},
        }
    )

    for pr in doc.get("prs") or []:
        if not isinstance(pr, dict):
            continue
        repo = str(pr.get("repository") or "unknown")
        iid = str(pr.get("iid") or pr.get("id") or "")
        snap_rel = str(pr.get("snapshot") or "")
        pr_hash: str | None = None
        missing: list[str] = []
        if snap_rel:
            candidate = task_dir / snap_rel.split(f"{task_key}/", 1)[-1]
            if candidate.is_file():
                pr_hash = _sha256_file(candidate)
            elif candidate.is_dir() and (candidate / "manifest.json").is_file():
                pr_hash = _sha256_file(candidate / "manifest.json")
            else:
                missing.append("snapshot")
        else:
            missing.append("snapshot")
        entries.append(
            {
                "kind": "pr",
                "id": f"{repo}:{iid}",
                "content_sha256": pr_hash,
                "coverage": {"missing": sorted(set(missing))},
            }
        )

    sessions_root = task_dir / "sessions"
    for sid in doc.get("sessions") or []:
        sid_str = str(sid)
        sdir = sessions_root / sid_str
        s_hash: str | None = None
        missing = []
        if sdir.is_dir():
            snaps = sorted(p for p in sdir.iterdir() if p.is_dir())
            if snaps:
                latest = snaps[-1]
                if (latest / "manifest.json").is_file():
                    s_hash = _sha256_file(latest / "manifest.json")
                elif (latest / "rollout.jsonl.gz").is_file():
                    s_hash = _sha256_file(latest / "rollout.jsonl.gz")
                else:
                    missing.append("rollout.jsonl.gz")
            else:
                missing.append("snapshot")
        else:
            missing.append("session_dir")
        entries.append(
            {
                "kind": "session",
                "id": sid_str,
                "content_sha256": s_hash,
                "coverage": {"missing": sorted(set(missing))},
            }
        )

    entries.sort(key=lambda item: (item["kind"], item["id"]))
    canonical = json.dumps(
        {"fingerprint_version": 1, "task_key": task_key, "entries": entries},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def build_index(tasks_root: Path, archive_sha: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for task_file in sorted(tasks_root.glob("*/*/*/task.json")):
        doc = json.loads(task_file.read_text(encoding="utf-8"))
        current = doc.get("current") or {}
        app, space_id, dima_id = str(doc["app"]), str(doc["space_id"]), str(doc["dima_id"])
        items.append(
            {
                "task_key": f"{app}/{space_id}/{dima_id}",
                "app": app,
                "space_id": space_id,
                "dima_id": dima_id,
                "title": str(doc.get("title", "")),
                "status": str(current.get("status", "")),
                "terminal_eligible": bool(current.get("terminal_review_eligible", False)),
                "evidence_fingerprint": _fingerprint(task_file.parent, doc),
                "has_prs": bool(doc.get("prs")),
                "has_sessions": bool(doc.get("sessions")),
            }
        )
    items.sort(key=lambda item: item["task_key"])
    return {
        "schema_version": 1,
        "fingerprint_version": 1,
        "archive_sha": archive_sha,
        "task_count": len(items),
        "tasks": items,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks_root", type=Path, help="Path to archive tasks/ directory")
    parser.add_argument("--archive-sha", required=True, help="Pinned Git SHA of the archive repo")
    parser.add_argument("--output", type=Path, default=None, help="Output JSON path (stdout when omitted)")
    args = parser.parse_args(argv)
    payload = json.dumps(build_index(args.tasks_root, args.archive_sha), ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
