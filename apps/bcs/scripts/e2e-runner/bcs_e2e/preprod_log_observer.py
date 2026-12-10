"""Preprod log observation and assertion runner.

The runner accepts two kinds of explicit correlation IDs and queries one of the
supported provider CLIs. It keeps the provider output in the Run-local state
directory and emits a small JSON assertion receipt summarizing whether the
queried rows satisfy the requested assertions.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Callable, Iterator, Sequence

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
TRACE_ID_RE = re.compile(r"^[0-9a-f]{16,64}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")
JSON_START_RE = re.compile(r"^\s*(\[|\{)", re.MULTILINE)
PROVIDERS = {"observ", "antlogs", "yuntu"}


PREPUB_REQUEST_ID_ENV = "BCS_E2E_PREPUB_REQUEST_ID"


def request_id_from_environment(default: str) -> str:
    """Use a case-scoped request ID when an e2e-runner exports one."""
    value = os.getenv(PREPUB_REQUEST_ID_ENV, "")
    if value and REQUEST_ID_RE.fullmatch(value):
        return value
    return default

class PreProdLogError(RuntimeError):
    pass


@dataclass(frozen=True)
class PreProdLogRequest:
    """A provider-independent request to query one remote log batch."""

    environment: str
    source: str
    app_name: str
    trace_id: str | None = None
    request_id: str | None = None
    start_time: str = ""
    end_time: str = ""
    page_size: int = 20
    limit: int = 50
    min_matches: int = 1
    timeout_seconds: int = 30
    must_contain: tuple[str, ...] = ()
    must_not_contain: tuple[str, ...] = ()
    region: str | None = None
    logstore: str | None = None
    machine_ip: str | None = None
    log_path: str | None = None

    def selector(self) -> str:
        return self.trace_id if self.trace_id else self.request_id or ""

    def validate(self) -> None:
        if self.environment not in {"dev", "sit", "sim", "pre", "gray", "publicdaily"}:
            raise PreProdLogError("environment must be one of dev|sit|sim|pre|gray|publicdaily")
        if self.source not in PROVIDERS:
            raise PreProdLogError("source must be one of observ|antlogs|yuntu")
        if not self.app_name or not self.selector():
            raise PreProdLogError("app_name and one correlation ID are required")
        if self.trace_id is not None and not TRACE_ID_RE.fullmatch(self.trace_id):
            raise PreProdLogError("trace_id must be 16..64 lowercase hex")
        if self.request_id is not None and not REQUEST_ID_RE.fullmatch(self.request_id):
            raise PreProdLogError("request_id is invalid")
        if not 1 <= self.page_size <= 500:
            raise PreProdLogError("page_size must be between 1 and 500")
        if not 1 <= self.limit <= 500:
            raise PreProdLogError("limit must be between 1 and 500")
        if self.min_matches < 1:
            raise PreProdLogError("min_matches must be at least 1")
        if not 1 <= self.timeout_seconds <= 300:
            raise PreProdLogError("timeout_seconds must be between 1 and 300")
        if not self.start_time or not self.end_time:
            raise PreProdLogError("start_time and end_time are required")
        if self.source == "observ" and not (self.machine_ip and self.log_path):
            raise PreProdLogError("observ source requires machine_ip and log_path")
        if self.source == "antlogs" and not (self.region and self.logstore):
            raise PreProdLogError("antlogs source requires region and logstore")

    def summary(self) -> dict[str, Any]:
        return {
            "environment": self.environment,
            "source": self.source,
            "app_name": self.app_name,
            "trace_id": self.trace_id,
            "request_id": self.request_id,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "page_size": self.page_size,
            "limit": self.limit,
        }


def parse_json_with_progress(raw: str) -> Any:
    """Parse a JSON document after optional progress/status lines."""
    cleaned = ANSI_ESCAPE_RE.sub("", raw)
    match = JSON_START_RE.search(cleaned)
    if match is None:
        raise PreProdLogError("provider did not return JSON")
    text = cleaned[match.start():]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        next_match = JSON_START_RE.search(text[1:])
        if next_match is None:
            raise PreProdLogError("provider returned malformed JSON") from None
        text = text[1 + next_match.start():]
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise PreProdLogError("provider returned malformed JSON") from None


def _extract_json_rows(value: Any) -> list[dict[str, Any]]:
    """Return the first provider row list; an empty list is valid ground truth."""

    def rows(candidate: Any) -> bool:
        return isinstance(candidate, list) and all(
            isinstance(row, dict) for row in candidate
        )

    def walk(candidate: Any) -> Iterator[list[dict[str, Any]]]:
        if rows(candidate):
            yield candidate
        if isinstance(candidate, dict):
            for key in ("data", "logs", "items", "rows", "list", "records"):
                child = candidate.get(key)
                if rows(child):
                    yield child
            for child in candidate.values():
                yield from walk(child)
        elif isinstance(candidate, list):
            for child in candidate:
                yield from walk(child)

    for candidate in walk(value):
        return candidate
    raise PreProdLogError("provider payload did not contain a row array")


def parse_provider_output(raw: str) -> list[dict[str, Any]]:
    return _extract_json_rows(parse_json_with_progress(raw))


def build_provider_command(request: PreProdLogRequest) -> list[str]:
    request.validate()
    selector = request.selector()
    if request.source == "yuntu":
        return [
            "yuntu-cli", "log", "simple-query", request.environment,
            "--app-name", request.app_name,
            "--query", selector,
            "--from", request.start_time,
            "--to", request.end_time,
            "--page-size", str(request.page_size),
            "--output", "json",
        ]
    if request.source == "antlogs":
        return [
            "antlogs-cli", "app_log", "query_app_log",
            "--region", request.region,
            "--app", request.app_name,
            "--logstore", request.logstore,
            "--begin", request.start_time,
            "--end", request.end_time,
            "--query", selector,
            "--pageSize", str(request.page_size),
            "--timeoutSec", str(request.timeout_seconds),
            "--output", "json",
        ]
    return [
        "observ", "log", "grep",
        "--ip", request.machine_ip,
        "--full-path", request.log_path,
        "--keyword", selector,
        "--time", request.end_time,
        "--limit", str(request.page_size),
        "--output", "json",
    ]


def evaluate_preprod_log_rows(
    request: PreProdLogRequest, rows: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    content_rows = []
    for row in rows:
        content_fields = [
            str(value) for key, value in row.items()
            if key in {"content", "message", "log"}
        ]
        content_rows.append("\n".join(content_fields) or str(row))
    selector = request.selector()
    matched_rows = [
        text for text in content_rows if selector in text
    ]
    matched_text = "\n".join(matched_rows)
    must_contain = {
        value: value in matched_text for value in request.must_contain
    }
    must_not_contain = {
        value: value not in matched_text for value in request.must_not_contain
    }
    passed = (
        len(matched_rows) >= request.min_matches
        and all(must_contain.values())
        and all(must_not_contain.values())
    )
    return {
        "status": "PASS" if passed else "FAIL",
        "matched_count": len(matched_rows),
        "row_count": len(content_rows),
        "must_contain_results": must_contain,
        "must_not_contain_results": must_not_contain,
    }


def execute_preprod_log_observation(
    request: PreProdLogRequest,
    *,
    state_dir: Path,
    run_id: str,
    confirm_run_id: str,
    command_runner: Callable[[Sequence[str]], str] | None = None,
) -> dict[str, Any]:
    if run_id != confirm_run_id:
        raise PreProdLogError("run_id and confirm_run_id must be identical")
    request.validate()
    command = build_provider_command(request)

    def default_runner(command: Sequence[str]) -> str:
        completed = subprocess.run(
            command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=request.timeout_seconds, check=False,
        )
        return completed.stdout or completed.stderr

    runner = command_runner or default_runner
    try:
        raw = runner(command)
        rows = parse_provider_output(raw)
    except PreProdLogError as error:
        return {
            "schema_version": 1,
            "contract": "preprod-log-observation-v1",
            "run_id": run_id,
            **request.summary(),
            "status": "BLOCKED",
            "error_type": "PreProdLogError",
            "error_detail": str(error),
        }
    except subprocess.TimeoutExpired:
        return {
            "schema_version": 1,
            "contract": "preprod-log-observation-v1",
            "run_id": run_id,
            **request.summary(),
            "status": "BLOCKED",
            "error_type": "TimeoutExpired",
        }
    result = {
        "schema_version": 1,
        "contract": "preprod-log-observation-v1",
        "run_id": run_id,
        **request.summary(),
        **evaluate_preprod_log_rows(request, rows),
    }
    # Keep Run-local evidence without using private literals in the report.
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "log-provider-output.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2) + "\n"
    )
    return result
