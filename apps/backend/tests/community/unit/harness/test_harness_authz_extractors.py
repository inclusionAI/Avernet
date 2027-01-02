"""Unit tests for harness permission-extractor fail-closed edge cases."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agentclaw.community.adapters.http.harness.router import (
    _extract_from_patch_record_id,
    _extract_from_scan_id,
    _progress_store,
    _resolve_authoritative_owner,
)


@pytest.fixture(autouse=True)
def _isolate_progress_store():
    for key in list(_progress_store.keys()):
        _progress_store.pop(key, None)
    yield
    for key in list(_progress_store.keys()):
        _progress_store.pop(key, None)


@pytest.mark.asyncio
async def test_permission_extractors_fail_closed_on_repo_errors_and_missing_injector():
    # Non-dict bot object with owner_id attribute is resolved accurately.
    obj_repo = MagicMock()
    obj_repo.get_by_id.return_value = SimpleNamespace(owner_id="u_owner")
    ctx_obj = SimpleNamespace(injector=MagicMock(get=MagicMock(return_value=obj_repo)))
    params = _resolve_authoritative_owner("bot_1", "u_stranger", ctx_obj)
    assert params.owner_id == "u_owner"

    # BotRepository error fails closed (sentinel owner, never caller-spoofed owner).
    failing_repo = MagicMock()
    failing_repo.get_by_id.side_effect = RuntimeError("db down")
    ctx_fail = SimpleNamespace(injector=MagicMock(get=MagicMock(return_value=failing_repo)))
    params = _resolve_authoritative_owner("bot_1", "u_stranger", ctx_fail)
    assert params.owner_id != "u_stranger"
    assert params.owner_id is not None

    # _extract_from_scan_id edge cases: None, invalid int, missing injector, DB error.
    ctx_no_inj = SimpleNamespace(injector=None)
    assert (await _extract_from_scan_id(None, ctx_no_inj)).bot_id is None
    assert (await _extract_from_scan_id("not-an-int", ctx_no_inj)).bot_id is None
    assert (await _extract_from_scan_id(7, ctx_no_inj)).owner_id is not None
    assert (await _extract_from_scan_id(7, ctx_fail)).owner_id is not None

    # Empty/whitespace bot_id with empty entity_id honors fail_closed_if_empty.
    for blank_bot_id in ("", "   ", None):
        params = _resolve_authoritative_owner(blank_bot_id, "", ctx_no_inj, fail_closed_if_empty=True)
        assert params.bot_id is None
        assert params.owner_id is not None

    # _extract_from_patch_record_id edge cases: None, invalid int, missing injector, DB error.
    assert (await _extract_from_patch_record_id(None, ctx_no_inj)).bot_id is None
    assert (await _extract_from_patch_record_id("not-an-int", ctx_no_inj)).bot_id is None
    assert (await _extract_from_patch_record_id(9, ctx_no_inj)).owner_id is not None
    assert (await _extract_from_patch_record_id(9, ctx_fail)).owner_id is not None
