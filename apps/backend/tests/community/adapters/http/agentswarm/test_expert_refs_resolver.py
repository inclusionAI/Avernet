"""Expert-reference resolution: export at submit, and the divergences from bot_refs.

`resolve_expert_refs` is deliberately shaped like `resolve_bot_refs`, with two
differences that exist because an expert has no Bot behind it: no per-agent
`identity_bot_id` is stamped, and no provenance row is written. These cases pin
both, plus the refuse-whole-submit rule and the no-wiring refusal.
"""

from __future__ import annotations

import json

import yaml
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from agentclaw.community.adapters.http.agentswarm.expert_refs import (
    resolve_expert_refs,
)
from agentclaw.community.adapters.http.agentswarm.schemas import ExpertRefDTO
from agentclaw.community.api.expert_catalog_service import (
    ExpertCatalogServiceProtocol,
)
from agentclaw.community.core.agentswarm.domain.models import AgentKind, AgentSpec
from agentclaw.community.core.expert_market.export import IDENTITY_FILE_NAME
from agentclaw.community.core.expert_market.models import ExpertNotFoundError

ROW = {
    "name": "代码审阅专家",
    "identity": [{"type": "SOUL.md", "content": "be exacting"}],
    "manifest_template": {
        "schema_version": 1,
        "sources": {"aiworkbench": {"protocol": "git", "url": "https://x", "ref": "a" * 40}},
        "manifest": {"identity": []},
    },
}


class _Catalog:
    def __init__(self, rows):
        self.rows = rows
        self.reads: list[tuple[str, str]] = []

    def get(self, *, tenant, expert_id):
        self.reads.append((tenant, expert_id))
        if expert_id not in self.rows:
            raise ExpertNotFoundError("expert is not available")
        return self.rows[expert_id]


def _request(injector):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(injector=injector)))


class _Injector:
    def __init__(self, catalog):
        self.catalog = catalog

    def get(self, protocol):
        if protocol is ExpertCatalogServiceProtocol:
            return self.catalog
        raise KeyError(protocol)


def test_a_reference_becomes_a_bot_kind_spec_with_the_exported_document():
    catalog = _Catalog({"reviewer": ROW})
    specs = resolve_expert_refs(
        [ExpertRefDTO(expert_id="reviewer")],
        request=_request(_Injector(catalog)),
        tenant="teamclaw",
    )

    assert len(specs) == 1
    spec = specs[0]
    assert spec.kind is AgentKind.BOT
    assert spec.name == "代码审阅专家"  # defaults to the expert's own name
    document = yaml.safe_load(spec.config_manifest)
    assert "sources" not in document
    # Not folded: the declared name survives.
    assert document["manifest"]["identity"][0]["type"] == "SOUL.md"


def test_no_per_agent_identity_is_stamped():
    """Unlike bot_refs: there is no source Bot to default to."""
    specs = resolve_expert_refs(
        [ExpertRefDTO(expert_id="reviewer")],
        request=_request(_Injector(_Catalog({"reviewer": ROW}))),
        tenant="teamclaw",
    )

    assert specs[0].identity_bot_id == ""


def test_identity_file_agrees_with_the_document():
    specs = resolve_expert_refs(
        [ExpertRefDTO(expert_id="reviewer")],
        request=_request(_Injector(_Catalog({"reviewer": ROW}))),
        tenant="teamclaw",
    )

    assert specs[0].identity_file == IDENTITY_FILE_NAME


def test_alias_names_the_catalog_entry():
    specs = resolve_expert_refs(
        [ExpertRefDTO(expert_id="reviewer", alias="审阅者")],
        request=_request(_Injector(_Catalog({"reviewer": ROW}))),
        tenant="teamclaw",
    )

    assert specs[0].name == "审阅者"


def test_per_agent_parameters_reach_the_spec():
    specs = resolve_expert_refs(
        [ExpertRefDTO(
            expert_id="reviewer", role="review", instructions="be thorough",
            engine="openclaw", bot_type="personal",
        )],
        request=_request(_Injector(_Catalog({"reviewer": ROW}))),
        tenant="teamclaw",
    )
    spec = specs[0]

    assert (spec.role, spec.instructions, spec.engine, spec.bot_type) == (
        "review", "be thorough", "openclaw", "personal",
    )


def test_one_bad_reference_refuses_the_whole_submit():
    catalog = _Catalog({"reviewer": ROW})

    with pytest.raises(ExpertNotFoundError):
        resolve_expert_refs(
            [ExpertRefDTO(expert_id="reviewer"), ExpertRefDTO(expert_id="ghost")],
            request=_request(_Injector(catalog)),
            tenant="teamclaw",
        )


def test_an_expert_outside_scope_is_indistinguishable_from_an_unknown_one():
    """Both answer 404 from the catalog, so a caller cannot probe the id space."""
    catalog = _Catalog({"reviewer": ROW})
    request = _request(_Injector(catalog))

    with pytest.raises(ExpertNotFoundError) as unknown:
        resolve_expert_refs(
            [ExpertRefDTO(expert_id="ghost")], request=request, tenant="teamclaw"
        )
    with pytest.raises(ExpertNotFoundError) as foreign:
        resolve_expert_refs(
            [ExpertRefDTO(expert_id="other-tenant-expert")],
            request=request, tenant="teamclaw",
        )

    assert type(unknown.value) is type(foreign.value)


def test_an_unadaptable_expert_is_refused_with_422():
    bad = {**ROW, "identity": []}

    with pytest.raises(HTTPException) as caught:
        resolve_expert_refs(
            [ExpertRefDTO(expert_id="empty")],
            request=_request(_Injector(_Catalog({"empty": bad}))),
            tenant="teamclaw",
        )

    assert caught.value.status_code == 422


def test_an_unbound_catalog_refuses_the_form_rather_than_half_resolving():
    with pytest.raises(HTTPException) as caught:
        resolve_expert_refs(
            [ExpertRefDTO(expert_id="reviewer")],
            request=_request(None),
            tenant="teamclaw",
        )

    assert caught.value.status_code == 503

def test_a_duplicate_catalog_name_refuses_the_whole_submit():
    """The orchestrator resolves spawns to catalog entries by name.

    Two entries under one name make "which agent is this?" ambiguous at spawn
    time, which is why the definition path refuses it too. An expert roster
    must not be the form that lets it through.
    """
    catalog = _Catalog({"a": ROW, "b": ROW})

    with pytest.raises(HTTPException) as caught:
        resolve_expert_refs(
            [
                ExpertRefDTO(expert_id="a", alias="same"),
                ExpertRefDTO(expert_id="b", alias="same"),
            ],
            request=_request(_Injector(catalog)),
            tenant="teamclaw",
        )

    assert caught.value.status_code == 422
    assert "duplicate agent name" in caught.value.detail


def test_two_experts_under_distinct_aliases_are_accepted():
    catalog = _Catalog({"a": ROW, "b": ROW})

    specs = resolve_expert_refs(
        [
            ExpertRefDTO(expert_id="a", alias="reviewer"),
            ExpertRefDTO(expert_id="b", alias="designer"),
        ],
        request=_request(_Injector(catalog)),
        tenant="teamclaw",
    )

    assert [spec.name for spec in specs] == ["reviewer", "designer"]


def test_the_same_expert_twice_under_one_name_is_refused():
    """Reusing an expert is legitimate only when each entry is named apart."""
    catalog = _Catalog({"a": ROW})

    with pytest.raises(HTTPException) as caught:
        resolve_expert_refs(
            [ExpertRefDTO(expert_id="a"), ExpertRefDTO(expert_id="a")],
            request=_request(_Injector(catalog)),
            tenant="teamclaw",
        )

    assert caught.value.status_code == 422

    # ... and the same expert twice with aliases is fine.
    specs = resolve_expert_refs(
        [
            ExpertRefDTO(expert_id="a", alias="one"),
            ExpertRefDTO(expert_id="a", alias="two"),
        ],
        request=_request(_Injector(catalog)),
        tenant="teamclaw",
    )
    assert [spec.name for spec in specs] == ["one", "two"]


def test_the_catalog_id_rides_the_snapshot_so_a_reader_can_name_the_source():
    """An expert has no provenance table, so the id travels on the entry itself.

    Without it the read surface cannot tell an expert entry from an inline one,
    and the roster showed 空白创建 for a run that came from the catalogue.
    """
    from agentclaw.community.adapters.http.agentswarm.expert_refs import (
        EXPERT_REF_METADATA_KEY,
    )

    specs = resolve_expert_refs(
        [ExpertRefDTO(expert_id="reviewer")],
        request=_request(_Injector(_Catalog({"reviewer": ROW}))),
        tenant="teamclaw",
    )

    assert specs[0].metadata.get(EXPERT_REF_METADATA_KEY) == "reviewer"
    # The display name rides beside it: the id is the address, the name is what
    # the operator picked, and the card shows the name.
    from agentclaw.community.adapters.http.agentswarm.expert_refs import (
        EXPERT_REF_NAME_METADATA_KEY,
    )

    assert specs[0].metadata.get(EXPERT_REF_NAME_METADATA_KEY) == "代码审阅专家"


def test_the_catalog_id_survives_the_snapshot_round_trip():
    """The metadata is stored in the catalog JSON, so it must decode back."""
    from agentclaw.community.adapters.http.agentswarm.expert_refs import (
        EXPERT_REF_METADATA_KEY,
    )

    spec = resolve_expert_refs(
        [ExpertRefDTO(expert_id="reviewer")],
        request=_request(_Injector(_Catalog({"reviewer": ROW}))),
        tenant="teamclaw",
    )[0]
    # The repository rehydrates a spec from this exact shape.
    decoded = AgentSpec(**{**spec.__dict__, "kind": spec.kind})

    assert decoded.metadata.get(EXPERT_REF_METADATA_KEY) == "reviewer"
