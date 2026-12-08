"""Resource cleanup registry and redacted E2E evidence recorder."""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

SENSITIVE_KEYS = frozenset(
    {
        "cookie",
        "set-cookie",
        "authorization",
        "iam_token",
        "x-iam-token",
        "token",
        "secret",
        "password",
    }
)


def redact_value(value: Any) -> Any:
    """Recursively mask credential-bearing fields before writing evidence."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).lower() in SENSITIVE_KEYS:
                cleaned[k] = "<REDACTED>"
            else:
                cleaned[k] = redact_value(v)
        return cleaned
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    return value


def resolve_git_revision(
    repo_root: Path | None = None, *, full_sha: bool = False
) -> dict[str, str]:
    """Read current Avernet HEAD commit without mutating the worktree."""
    root = repo_root or Path.cwd()
    args = [] if full_sha else ["--short=12"]
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", *args, "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        sha = "unknown"
    return {"avernet": sha}


def _image_ids_from_env() -> Any:
    value = os.environ.get("E2E_IMAGE_IDS", "").strip()
    if not value:
        return None
    if value.startswith(("{", "[", '"')):
        return json.loads(value)
    return [image.strip() for image in value.split(",") if image.strip()]


@dataclass
class AssertionRecord:
    """Single deterministic check result inside an E2E test."""

    id: str
    passed: bool
    expected: Any
    actual: Any
    note: str = ""


@dataclass
class CleanupEntry:
    """Registered temporary resource to be destroyed in reverse order."""

    kind: str
    resource_id: str
    cleaner: Callable[[], None] = field(repr=False)


class ResourceRegistry:
    """Tracks temporary resources created during a case and cleans them LIFO."""

    def __init__(self) -> None:
        self._entries: list[CleanupEntry] = []

    def register(self, kind: str, resource_id: str, cleaner: Callable[[], None]) -> None:
        self._entries.append(CleanupEntry(kind=kind, resource_id=resource_id, cleaner=cleaner))

    def cleanup_all(self) -> dict[str, Any]:
        if not self._entries:
            return {"status": "NOT_NEEDED", "items": []}

        results: list[dict[str, Any]] = []
        any_failed = False
        for entry in reversed(self._entries):
            try:
                entry.cleaner()
                results.append(
                    {"kind": entry.kind, "resource_id": entry.resource_id, "status": "PASS"}
                )
            except Exception as exc:
                any_failed = True
                results.append(
                    {
                        "kind": entry.kind,
                        "resource_id": entry.resource_id,
                        "status": "FAIL",
                        "error": str(exc),
                    }
                )
        return {"status": "FAIL" if any_failed else "PASS", "items": results}


class E2ERecorder:
    """Collects exact assertions and writes redacted result.json artifacts."""

    def __init__(
        self,
        *,
        case_id: str,
        layer: str,
        suite: str = "",
        covers: tuple[str, ...] = (),
        profile: str | None = None,
        case_run_id: str | None = None,
        source_revision: dict[str, str] | None = None,
        runtime_images: dict[str, str] | None = None,
    ) -> None:
        self.case_id = case_id
        self.layer = layer
        self.suite = suite
        self.covers = list(covers)
        self.profile = profile or os.environ.get("E2E_PROFILE", "local")
        self.case_run_id = case_run_id or f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        avernet_sha = os.environ.get("E2E_AVERNET_SHA", "").strip()
        if not avernet_sha:
            revision = source_revision or resolve_git_revision(Path(__file__).resolve().parents[3], full_sha=True)
            avernet_sha = revision.get("avernet", "unknown")
        self.source_revision = source_revision or {"avernet": avernet_sha[:12]}
        self.runtime_images = runtime_images or {}
        self.revision = {
            "avernet_sha": avernet_sha if avernet_sha != "unknown" else None,
            "ocb_sha": os.environ.get("E2E_OCB_SHA", "").strip() or None,
            "gitlink_sha": os.environ.get("E2E_GITLINK_SHA", "").strip() or None,
        }
        self.image_ids = _image_ids_from_env()
        self.assertions: list[AssertionRecord] = []
        self.blocked_reason: str | None = None
        self.not_run_reason: str | None = None
        self.artifacts: list[str] = []
        self._started_at = time.monotonic()

    def expect(self, assertion_id: str, actual: Any, expected: Any, *, note: str = "") -> bool:
        """Record an exact equality check and raise AssertionError if false."""
        passed = actual == expected
        redacted_expected = redact_value(expected)
        redacted_actual = redact_value(actual)
        self.assertions.append(
            AssertionRecord(
                id=assertion_id,
                passed=passed,
                expected=redacted_expected,
                actual=redacted_actual,
                note=note,
            )
        )
        if not passed:
            raise AssertionError(
                f"[{self.case_id}] assertion {assertion_id!r} failed: "
                f"expected={redacted_expected!r}, actual={redacted_actual!r}" + (f" ({note})" if note else "")
            )
        return True

    def mark_blocked(self, reason: str) -> None:
        self.blocked_reason = reason

    def mark_not_run(self, reason: str) -> None:
        self.not_run_reason = reason

    def compute_business_status(self) -> str:
        if self.not_run_reason:
            return "NOT_RUN"
        if self.blocked_reason:
            return "BLOCKED"
        if not self.assertions:
            return "FAIL"
        return "PASS" if all(a.passed for a in self.assertions) else "FAIL"

    def build_result(self, cleanup_report: dict[str, Any] | None = None) -> dict[str, Any]:
        business_status = self.compute_business_status()
        cleanup = cleanup_report or {"status": "NOT_NEEDED", "items": []}
        residual_warning = business_status == "PASS" and cleanup.get("status") == "FAIL"
        return {
            "schema_version": 1,
            "case_id": self.case_id,
            "case_run_id": self.case_run_id,
            "layer": self.layer,
            "suite": self.suite,
            "covers": self.covers,
            "profile": self.profile,
            "source_revision": self.source_revision,
            "runtime_images": self.runtime_images,
            "meta": {"revision": self.revision, "image_ids": redact_value(self.image_ids)},
            "status": business_status,
            "blocked_reason": self.blocked_reason,
            "not_run_reason": self.not_run_reason,
            "duration_seconds": round(time.monotonic() - self._started_at, 3),
            "assertions": [asdict(a) for a in self.assertions],
            "cleanup": cleanup,
            "residual_warning": residual_warning,
            "artifacts": list(self.artifacts),
        }

    def write_result(self, output_dir: Path, cleanup_report: dict[str, Any] | None = None) -> Path:
        case_dir = output_dir / self.case_id / self.case_run_id
        case_dir.mkdir(parents=True, exist_ok=True)
        out_path = case_dir / "result.json"
        payload = self.build_result(cleanup_report=cleanup_report)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return out_path
