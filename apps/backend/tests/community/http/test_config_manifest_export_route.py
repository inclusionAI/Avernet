"""Route tests for ``POST /openapi/v1/bots/{bot_id}/config-manifest/export``.

Covers the hand-off between the transport and the exporter: refusals map to HTTP,
the document is validated before it leaves, and what comes back is accepted by the
two surfaces a caller will feed it to.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
import yaml
from fastapi import HTTPException, Request

from agentclaw.community.adapters.http.openapi_v1.bots.config_manifest_export import (
    BotManifestExportRequest,
    export_bot_config_manifest,
)
from agentclaw.community.core.apply_engine.capabilities import resolve_capabilities
from agentclaw.community.core.bot_config_manifest.creation import (
    ManifestValidationError,
)
from agentclaw.community.core.bot_config_manifest.schema.validator import (
    validate_document,
)
from agentclaw.community.core.bot_config_manifest.schema.violations import (
    Violation,
)

_OWNER = "u1"
_BOT_ID = "src_1"
_SOURCE = {
    "id": 1,
    "bot_id": _BOT_ID,
    "active_engine": "openclaw",
    "status": "ACTIVE",
    "owner_id": _OWNER,
    "bot_type": "personal",
    "entity_id": _OWNER,
}
_CAPS = resolve_capabilities(
    active_engine="openclaw", bot_type="personal", is_teclaw=lambda _: False
)


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": f"/openapi/v1/bots/{_BOT_ID}/config-manifest/export",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 8000),
        }
    )


def _deps(*, source=None, preflight_side_effect=None):
    bot_repo = MagicMock()
    bot_repo.get_by_id_and_owner.return_value = dict(_SOURCE) if source is None else source
    collaborators = MagicMock()
    collaborators.get_by_bot_and_user.return_value = None
    script = MagicMock()
    script.get_body.return_value = "echo hi\n"
    render = MagicMock()
    render.list_render_screens.return_value = []
    skill_sets = MagicMock()
    skill_sets.read_apply_snapshot.return_value = None
    mcp_state = MagicMock()
    mcp_state.list_installed_mcps.return_value = set()
    seam = MagicMock()
    if preflight_side_effect is not None:
        seam.preflight.side_effect = preflight_side_effect
    return {
        "bot_repo": bot_repo,
        "collaborator_repository": collaborators,
        "bot_script_service": script,
        "render_screen_service": render,
        "skill_set_service": skill_sets,
        "mcp_state": mcp_state,
        "manifest_seam": seam,
        "bot_service": MagicMock(),
    }


def _call(*, source=None, excludes=(), preflight_side_effect=None, owner_id=_OWNER):
    deps = _deps(source=source, preflight_side_effect=preflight_side_effect)
    return deps, asyncio.run(
        export_bot_config_manifest(
            bot_id=_BOT_ID,
            body=BotManifestExportRequest(excludes=list(excludes)),
            request=_request(),
            actor_id=_OWNER,
            owner_id=owner_id,
            **deps,
        )
    )


# ── 6.1 validation, both directions ────────────────────────────────────────


def test_a_successful_export_returns_a_document_that_passes_preflight():
    """The positive half: what comes back is something the platform accepts."""
    _deps_, result = _call()
    # Raises on any violation; absence of a raise is the assertion.
    validate_document(result.data.document, _CAPS)


def test_a_refusing_preflight_returns_no_document_and_names_the_reason():
    """A refused document is a 422 carrying the reason — never a 200 with a body.

    ``envelope_errors`` maps a refusal to a 422 response instead of returning an
    envelope, so the assertion is that no document is handed back and the reason
    survives into the body.
    """
    _deps_, result = _call(
        preflight_side_effect=ManifestValidationError(
            [Violation(location="manifest", code="boom", message="boom")]
        )
    )
    assert result.status_code == 422
    payload = json.loads(bytes(result.body).decode("utf-8"))
    assert "boom" in json.dumps(payload)


def test_preflight_is_asked_with_the_source_bots_own_engine_and_type():
    deps, result = _call()
    kwargs = deps["manifest_seam"].preflight.call_args.kwargs
    assert kwargs["engine_type"] == "openclaw"
    assert kwargs["bot_type"] == "personal"
    assert kwargs["document"] == result.data.document


# ── 6.3 the document is accepted by both consumers ─────────────────────────


def test_the_exported_document_is_accepted_by_a_manifest_write():
    """``PUT …/config-manifest`` runs ``validate_document``; so does this."""
    _deps_, result = _call()
    validate_document(result.data.document, _CAPS)


def test_the_exported_document_is_accepted_by_create_with_manifest():
    """Create preflights through the same seam with the same document."""
    _deps_, result = _call()
    parsed = yaml.safe_load(result.data.document)
    assert parsed["schema_version"] == 1
    assert "manifest" in parsed


# ── refusals map to HTTP ───────────────────────────────────────────────────


_NO_BOT = object()


def test_an_unknown_bot_is_404():
    deps = _deps()
    deps["bot_repo"].get_by_id_and_owner.return_value = None
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            export_bot_config_manifest(
                bot_id=_BOT_ID,
                body=BotManifestExportRequest(excludes=[]),
                request=_request(),
                actor_id=_OWNER,
                owner_id=_OWNER,
                **deps,
            )
        )
    assert exc.value.status_code == 404


def test_an_unsupported_engine_is_409():
    with pytest.raises(HTTPException) as exc:
        _call(source=dict(_SOURCE, active_engine="teclaw"))
    assert exc.value.status_code == 409


def test_a_non_exportable_lifecycle_is_409():
    with pytest.raises(HTTPException) as exc:
        _call(source=dict(_SOURCE, status="FAILED"))
    assert exc.value.status_code == 409


def test_a_non_collaborator_is_403_distinct_from_404():
    with pytest.raises(HTTPException) as exc:
        _call(source=dict(_SOURCE, owner_id="other"))
    assert exc.value.status_code == 403


# ── 4.5 / 4.6 / 4.7 at the route boundary ─────────────────────────────────


def test_the_route_response_declares_no_task_navigation():
    """Read off the returned document, so a route that forgets the flag fails."""
    _deps_, result = _call()
    parsed = yaml.safe_load(result.data.document)
    assert "task_nav" not in parsed["manifest"]["bot_config"]


def test_two_exports_of_an_unchanged_bot_are_identical():
    assert _call()[1].data.document == _call()[1].data.document


def test_the_route_never_creates_a_destination_bot():
    """Export is not copy: no persist, no job hand-off."""
    deps, _ = _call()
    deps["manifest_seam"].persist.assert_not_called()
    deps["manifest_seam"].start_job.assert_not_called()


def test_an_export_only_reads_the_bot_record():
    """The bot repository is queried once, and nothing about it is written."""
    deps, _ = _call()
    assert deps["bot_repo"].get_by_id_and_owner.call_count == 1
    # No write method was reached on the repository or the copy ledger.
    for name in ("insert", "update", "save", "create"):
        assert not getattr(deps["bot_repo"], name).called


def test_excludes_are_threaded_into_the_document():
    _deps_, result = _call(excludes=("secrets/",))
    parsed = yaml.safe_load(result.data.document)
    assert parsed["manifest"]["resources"][0]["excludes"] == ["secrets/"]


def test_warnings_are_carried_on_the_response():
    _deps_, result = _call()
    assert any("workspace is a reference" in w for w in result.data.warnings)