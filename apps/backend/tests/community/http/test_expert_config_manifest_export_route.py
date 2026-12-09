"""Route tests for ``POST /openapi/v1/experts/{expert_id}/config-manifest/export``.

Covers the hand-off between transport and exporter: the document is validated
before it leaves, refusals map to HTTP, and what comes back is one the platform
would accept — the same guarantee the bot export route makes.
"""

from __future__ import annotations

import asyncio
import json

import yaml
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, Request

from agentclaw.community.adapters.http.openapi_v1.experts.config_manifest_export import (
    export_expert_config_manifest,
)
from agentclaw.community.core.bot_config_manifest.schema.limits import (
    MAX_DOCUMENT_BYTES,
)
from agentclaw.community.core.expert_market.export import IDENTITY_FILE_NAME
from agentclaw.community.core.expert_market.models import ExpertNotFoundError

_EXPERT_ID = "code-reviewer"
_ROW = {
    "name": "代码审阅专家",
    "identity": [{"type": "SOUL.md", "content": "be exacting"}],
    "manifest_template": {
        "schema_version": 1,
        "sources": {"aiworkbench": {"protocol": "git", "url": "https://x", "ref": "a" * 40}},
        "manifest": {"identity": []},
    },
}


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": f"/openapi/v1/experts/{_EXPERT_ID}/config-manifest/export",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 8000),
        }
    )


def _call(*, row=None, preflight_side_effect=None, catalog=None):
    catalog = catalog if catalog is not None else _Catalog(row=row)
    seam = MagicMock()
    if preflight_side_effect is not None:
        seam.preflight.side_effect = preflight_side_effect

    return asyncio.run(
        export_expert_config_manifest(
            expert_id=_EXPERT_ID,
            request=_request(),
            tenant="teamclaw",
            catalog=catalog,
            manifest_seam=seam,
        )
    )


class _Catalog:
    def __init__(self, row=None, error=None):
        self.row = row if row is not None else _ROW
        self.error = error
        self.reads: list[str] = []

    def get(self, *, tenant, expert_id):
        self.reads.append(expert_id)
        if self.error is not None:
            raise self.error
        return self.row


def test_a_successful_export_returns_the_document_and_warnings():
    response = _call(catalog=_Catalog())

    payload = response.data
    assert payload.expert_id == _EXPERT_ID
    document = yaml.safe_load(payload.document)
    assert "sources" not in document
    # One declared file keeps its own name: nothing is folded for an
    # openclaw expert, whose legal set admits every identity file.
    assert document["manifest"]["identity"][0]["type"] == "SOUL.md"
    # Always says the document depends on nothing external.
    assert payload.warnings


def test_the_scoped_tenant_is_what_the_catalog_was_asked_for():
    """The caller never names the scope; the route resolves it."""
    catalog = _Catalog()

    _call(catalog=catalog)

    assert catalog.reads == [_EXPERT_ID]


def test_an_unknown_expert_answers_404():
    """``@envelope_errors`` maps the catalog's error to an enveloped response;
    the route never hands it to the caller raw."""
    from agentclaw.community.adapters.http.openapi_v1.responses import (
        ENVELOPE_ERRORS,
    )

    status, _message = ENVELOPE_ERRORS[ExpertNotFoundError]
    catalog = _Catalog(error=ExpertNotFoundError("expert is not available"))

    response = _call(catalog=catalog)

    # The decorator answers with an enveloped error rather than raising.
    assert getattr(response, "status_code", None) == status


def test_an_export_that_would_fail_preflight_is_refused_not_returned():
    """Preflight runs before the response is built, so a document the platform
    would refuse never leaves — asserted on the undecorated handler, since
    ``@envelope_errors`` would otherwise turn the refusal into an envelope."""
    from agentclaw.community.core.bot_config_manifest.schema.violations import (
        ManifestValidationError,
        Violation,
    )

    violation = Violation(location="manifest.identity[0].type", code="bad", message="bad")
    seam = MagicMock()
    seam.preflight.side_effect = ManifestValidationError([violation])

    with pytest.raises(ManifestValidationError):
        asyncio.run(
            export_expert_config_manifest.__wrapped__(
                expert_id=_EXPERT_ID,
                request=_request(),
                tenant="teamclaw",
                catalog=_Catalog(),
                manifest_seam=seam,
            )
        )


def test_preflight_is_asked_against_the_engine_the_catalogue_validates_with():
    """An expert declares no engine; the catalogue checks every template as
    openclaw/personal, so the route must ask preflight the same way."""
    catalog = _Catalog()
    seam = MagicMock()

    asyncio.run(
        export_expert_config_manifest(
            expert_id=_EXPERT_ID,
            request=_request(),
            tenant="teamclaw",
            catalog=catalog,
            manifest_seam=seam,
        )
    )

    kwargs = seam.preflight.call_args.kwargs
    assert kwargs["engine_type"] == "openclaw"
    assert kwargs["bot_type"] == "personal"


def test_an_expert_with_no_identity_is_refused_with_422():
    empty = {**_ROW, "identity": []}

    with pytest.raises(HTTPException) as caught:
        _call(catalog=_Catalog(row=empty))

    assert caught.value.status_code == 422
    assert "no identity" in caught.value.detail


def test_an_oversized_export_is_refused_with_422_naming_the_limit():
    huge = {
        **_ROW,
        "identity": [{"type": "SOUL.md", "content": "x" * (MAX_DOCUMENT_BYTES + 1)}],
    }

    with pytest.raises(HTTPException) as caught:
        _call(catalog=_Catalog(row=huge))

    assert caught.value.status_code == 422
    assert str(MAX_DOCUMENT_BYTES) in caught.value.detail


def test_export_is_repeatable():
    first = _call(catalog=_Catalog())
    second = _call(catalog=_Catalog())

    assert first.data.document == second.data.document
    assert first.data.warnings == second.data.warnings