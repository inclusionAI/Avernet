"""Read one verified evaluation snapshot without remote lookup."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from .errors import CapabilityNotGranted

CAPABILITY = "evaluation.feedback@1"
SCHEMA = "evaluation.feedback/v1"
MAX_BYTES = 8 * 1024 * 1024


def mounted_feedback(root: Path, sha: str | None) -> dict[str, Any] | None:
    if sha is not None:
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise ValueError("invalid feedback digest")
        path = root / "evaluation" / (sha + ".json")
        if path.resolve() != path or not path.is_file() or path.stat().st_size > MAX_BYTES:
            raise ValueError("invalid feedback mount")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError("evaluation feedback changed")
        return json.loads(raw)
    return None


class LocalEvaluation:
    """Combine read-only snapshots with the existing, independently granted train port."""

    def __init__(self, train: Any, granted: bool, record: dict[str, Any] | None) -> None:
        self._train = train
        self._granted = granted
        if record is not None and not granted:
            raise CapabilityNotGranted(CAPABILITY)
        if record is not None and record.get("schema_version") != SCHEMA:
            raise ValueError("expected one evaluation feedback snapshot")
        self._record = deepcopy(record) if record else {}

    async def add_train_cases(self, cases: list[dict[str, Any]]) -> list[str]:
        return await self._train.add_train_cases(cases)

    async def start_train(self, workspace: Any, *, idempotency_key: str) -> str:
        return await self._train.start_train(workspace, idempotency_key=idempotency_key)

    def _get(self) -> dict[str, Any]:
        if not self._granted:
            raise CapabilityNotGranted(CAPABILITY)
        return self._record

    async def root_causes(self) -> dict[str, Any] | None:
        """Bounded analysis for prompts. Case detail is available separately."""
        return deepcopy(self._get().get("root_causes"))

    async def summary(self) -> dict[str, Any] | None:
        return deepcopy(self._get().get("summary"))

    async def list_cases(self, *, outcome: str | None = None) -> list[dict[str, Any]]:
        cases = self._get().get("cases", [])
        if outcome is not None and outcome not in {"passed", "failed", "unscored"}:
            raise ValueError("invalid case outcome")
        # Listing failures must not expand hundreds of test names into a prompt.
        keys = ("case_id", "outcome", "reason_code", "document")
        return [
            {k: c[k] for k in keys if k in c} for c in cases if outcome is None or c["outcome"] == outcome
        ]

    async def get_case(self, case_id: str) -> dict[str, Any]:
        for case in self._get().get("cases", []):
            if case["case_id"] == case_id:
                return deepcopy(case)
        raise KeyError("unknown evaluation case")

    async def list_documents(self) -> list[str]:
        return sorted(self._get().get("documents", {}))

    async def read_document(self, name: str) -> bytes:
        files = self._get().get("documents", {})
        if name not in files:
            raise FileNotFoundError("unknown evaluation document")
        return files[name].encode("utf-8")
