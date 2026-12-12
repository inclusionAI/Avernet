#!/usr/bin/env python3
"""Keep relationship diagnostics outside business contracts and Core policy."""
from pathlib import Path
import sys
import tomllib


def violations(root: Path) -> list[str]:
    errors = []
    auxiliary = root / "crates/auxiliary/bcs-edge-log-context"
    manifest = tomllib.loads((auxiliary / "Cargo.toml").read_text())
    for section in ("dependencies", "build-dependencies"):
        unexpected = set(manifest.get(section, {})) - {"tokio"}
        if unexpected:
            errors.append(f"log context must remain a Tokio-only leaf: {sorted(unexpected)}")
    api = root / "crates/service-api/bcs-service-api"
    manifest = tomllib.loads((api / "Cargo.toml").read_text())
    if "bcs-edge-log-context" in manifest.get("dependencies", {}):
        errors.append("Service API must not depend on edge log context")
    for source in (api / "src").rglob("*.rs"):
        text = source.read_text()
        if any(token in text for token in ("EdgeLogContext", "EdgeLogSubject", "mod edge_log", "bcs_edge_log_context")):
            errors.append(f"log runtime exported by contract: {source.relative_to(root)}")
    for relative in ("types/directed_edge.rs", "application/v1/directed_edge.rs"):
        text = (api / "src" / relative).read_text()
        if "pub trace_id:" in text or "pub request_id:" in text:
            errors.append(f"log-only fields in directed business contract: {relative}")
    core = (root / "crates/services/bcs-edge-permission/src/directed.rs").read_text()
    if any(token in core for token in ("application::", "DirectedEdgeManagement", "bcs_edge_log_context")):
        errors.append("directed Core must not own application orchestration or log context")
    app = tomllib.loads((root / "crates/application/v1/bcs-app-directed-edge/Cargo.toml").read_text())
    allowed = {"async-trait", "bcs-service-api", "bcs-edge-log-context", "tracing"}
    if set(app.get("dependencies", {})) - allowed:
        errors.append("directed application must depend on contracts, not concrete stores/Core or transport")
    return errors


if __name__ == "__main__":
    errors = violations(Path(__file__).resolve().parents[2])
    for error in errors:
        print(f"FAIL [EDGE-LOG]: {error}")
    if not errors:
        print("PASS [EDGE-LOG]: leaf context, clean contracts and directed application/Core separation")
    sys.exit(bool(errors))
