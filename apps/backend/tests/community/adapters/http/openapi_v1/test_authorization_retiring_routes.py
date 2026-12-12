"""Authorization checks shared by retiring routes and their replacements."""

from __future__ import annotations

import importlib
import inspect

import pytest

from agentclaw.community.adapters.http.openapi_v1.authorization import AUTHORIZATION, INHERITED, Check
from agentclaw.community.core.bot_collaborator.models import PermissionLevel

#: Retiring addresses that keep a check of their own, so their replacement may
#: migrate without them.
#:
#: Every entry here must *also* be one the seam could not adjudicate anyway —
#: asserted below, so this cannot become a place to park a twin that simply was
#: not migrated. These four reach ``_bot_behind``, which calls
#: ``skill_query_service.get_local_skill`` and therefore
#: ``_require_view_access`` — a MEMBER check on the bot the skill record names.
#: This feature does not touch that module; deferring the three current skills
#: rows that share it is precisely what keeps it in place.
#:
#: The other fourteen are the query/body-addressed resources and routines
#: retirements: their paths carry no ``{bot_id}`` for a ``Check`` gate to read
#: either, and their shims pin the owner to the caller
#: (``deprecated._requery.pin_owner_to_user``), so the owner resolves as it
#: always did at these addresses. The replacement's collaborator bars are had
#: at the replacement address only — retiring is not a way around them, and
#: the pin's presence is the lives-on test below.
_PINNED_TWINS = frozenset(
    {
        ("GET", "/openapi/v1/bots/resources"),
        ("DELETE", "/openapi/v1/bots/resources"),
        ("GET", "/openapi/v1/bots/resources/download"),
        ("POST", "/openapi/v1/bots/resources/mkdir"),
        ("GET", "/openapi/v1/bots/resources/preview"),
        ("GET", "/openapi/v1/bots/resources/stat"),
        ("POST", "/openapi/v1/bots/resources/upload"),
        ("GET", "/openapi/v1/bots/routines"),
        ("POST", "/openapi/v1/bots/routines"),
        ("DELETE", "/openapi/v1/bots/routines/{routine_id}"),
        ("GET", "/openapi/v1/bots/routines/{routine_id}"),
        ("PATCH", "/openapi/v1/bots/routines/{routine_id}"),
        ("POST", "/openapi/v1/bots/routines/{routine_id}/run"),
        ("GET", "/openapi/v1/bots/routines/{routine_id}/runs"),
    }
)
_TWINS_CHECKED_INDEPENDENTLY = frozenset(
    {
        ("GET", "/openapi/v1/bots/skills/{skill_id}"),
        ("DELETE", "/openapi/v1/bots/skills/{skill_id}"),
        ("POST", "/openapi/v1/bots/skills/{skill_id}/activate"),
        ("POST", "/openapi/v1/bots/skills/{skill_id}/deactivate"),
    }
) | _PINNED_TWINS


def test_the_pinned_twins_owner_is_really_the_caller():
    """The pinned exemption is only true while the pin is there.

    Being unadjudicable is what makes a pinned twin *permissible*; what makes it
    *safe* is that its shim takes the owner off the wire and binds it to the
    validated caller — so a collaborator cannot reach around the replacement's
    bars through an address no gate reads. Delete the pin (or re-publish the
    handler there unshimmed) and this fails before the sibling test ever
    notices the twin stopped being exempt.
    """
    import inspect
    from agentclaw.community.adapters.http.openapi_v1.deprecated import (
        _resources,
        _routines,
    )

    offending = []
    for group in (_resources.router, _routines.router, _routines.create_router):
        for route in group.routes:
            pinned_methods = {
                m
                for m in (getattr(route, "methods", None) or ())
                if (m, route.path) in _PINNED_TWINS
            }
            if pinned_methods and "owner_id" in inspect.signature(
                route.endpoint
            ).parameters:
                offending.extend(f"{m} {route.path}" for m in sorted(pinned_methods))
    assert not offending, (
        "these pinned retiring addresses publish an owner_id parameter, so the "
        "frozen contract grew a capability and the pin no longer holds: "
        + ", ".join(offending)
    )


def _replacement_rule(method: str, legacy_path: str, replacement_path: str):
    """The rule governing the address that replaced this one, or raise.

    Usually the same method at a new path. One pair (auth-status) kept its path
    and changed method, so resolve by path while excluding the legacy row
    itself. Anything that resolves to neither is raised rather than skipped: a
    silent ``None`` here would quietly excuse the very twin this exists to
    catch.
    """
    candidates = {
        key: rule
        for key, rule in AUTHORIZATION.items()
        if key[1] == replacement_path and key != (method, legacy_path)
    }
    if (method, replacement_path) in candidates:
        return candidates[(method, replacement_path)]
    # Only where the address kept its path and changed method — auth-status, the
    # single such pair. Allowing it generally would bind a twin to an unrelated
    # operation's rule whenever a path happened to be down to one row.
    if legacy_path == replacement_path and len(candidates) == 1:
        return next(iter(candidates.values()))
    raise AssertionError(
        f"cannot tell which rule replaced {method} {legacy_path}: "
        f"{replacement_path} carries {sorted(candidates)}. Resolve it here "
        "rather than letting the twin check skip this address."
    )


def test_a_retiring_twin_migrates_with_its_replacement():
    """A twin left behind when its replacement gains ``Check`` is a hole.

    The retiring addresses under ``deprecated/`` re-register the *replacement's*
    endpoint under their own key. That is why they are checked at all today: the
    service-level permission call sits inside the shared handler, so both
    addresses reach it. The seam does not work that way — ``PublicAPIRoute``
    attaches the gate per route, and a twin whose row says ``INHERITED`` gets
    nothing.

    So when a group flips its rows to ``Check`` and deletes the service call the
    twin was relying on, that twin serves unguarded unless something else covers
    it. Nothing else in this file would notice: the burn-down counts
    ``ServiceChecked`` rows, and an abandoned twin is ``INHERITED``.

    Not hypothetical for this package. ``_collection_shim`` in
    ``deprecated/skills.py`` records that the legacy skills addresses shipped
    without their grant check for exactly one commit, for exactly this reason —
    ``legacy_route`` registers an endpoint, not a route, so route-level
    dependencies do not carry across. ``admission.py`` answered it by deriving
    each legacy address's mode from its replacement; ``authorization.py``
    deliberately does not derive, so this asserts what derivation would have
    guaranteed.

    Two remedies, and the second is not a loophole: a twin either carries
    ``Check`` itself, or keeps a check of its own and is recorded above. The
    second exists because the first is *impossible* for some twins — a legacy
    address with no ``{bot_id}`` on its path cannot carry ``Check`` at all, since
    ``_assert_check_rows_are_enforceable`` refuses exactly that. Without it the
    two guards would deadlock the moment Task 9 migrates the skills
    ``{skill_id}`` operations: this test would demand ``Check`` on their twins
    and assembly would refuse it.
    """
    from agentclaw.community.adapters.http.openapi_v1.deprecated import LEGACY_ROUTES

    abandoned = []
    mismatched = []
    for (method, legacy_path), replacement_path in LEGACY_ROUTES.items():
        replacement = _replacement_rule(method, legacy_path, replacement_path)
        if not isinstance(replacement, Check):
            continue
        if (method, legacy_path) in _TWINS_CHECKED_INDEPENDENTLY:
            continue
        twin = AUTHORIZATION.get((method, legacy_path))
        if not isinstance(twin, Check):
            abandoned.append(f"{method} {legacy_path} -> {replacement_path}")
        elif (
            twin.level is not replacement.level
            or twin.edit_lock is not replacement.edit_lock
        ):
            # Matching bars, not merely both being Check. Tasks 12 and 13 bring
            # ADMIN and OWNER rows, and a MEMBER twin of an ADMIN replacement is
            # a way around the bar rather than a copy of it.
            mismatched.append(
                f"{method} {legacy_path} at {twin!r} "
                f"but {replacement_path} at {replacement!r}"
            )

    assert not abandoned, (
        "these retiring addresses share a handler with a replacement that now "
        "carries Check, but did not migrate with it — the gate attaches per "
        "route, so they are served with whatever the deleted service call used "
        "to provide, which is nothing: " + ", ".join(sorted(abandoned))
    )
    assert not mismatched, (
        "these retiring addresses migrated with their replacement but at a "
        "different bar or lock requirement, so the old address is a way around "
        "the new one: " + ", ".join(sorted(mismatched))
    )


def test_independently_checked_twins_could_not_have_migrated_anyway():
    """The exemption above must be forced, never chosen.

    A twin that *could* carry ``Check`` and simply was not migrated is the exact
    hole the sibling test exists to catch, so exempting one would defeat it. Each
    entry must therefore be an address the seam cannot adjudicate at all: no
    ``{bot_id}`` on its path, which ``_assert_check_rows_are_enforceable``
    refuses outright.
    """
    avoidable = sorted(
        f"{method} {path}"
        for method, path in _TWINS_CHECKED_INDEPENDENTLY
        if "{bot_id}" in path
    )

    assert not avoidable, (
        "these twins carry {bot_id} on their path, so they could migrate with "
        "their replacement and must not be exempted from doing so: "
        + ", ".join(avoidable)
    )


def test_the_check_the_exempted_twins_rely_on_still_exists():
    """The exemption is only true while that check is there.

    Being unadjudicable is what makes an exemption *permissible*; it is not what
    makes it *safe*. The four exempted twins are covered because ``_bot_behind``
    calls ``get_local_skill``, which calls ``_require_view_access``, which
    refuses a caller below MEMBER on the bot the skill record names. Delete that
    and the exemption silently becomes a hole — the sibling test would keep
    passing, since it only asks whether the twin could have migrated.

    Pinned the way ``test_service_level_edit_locks_are_untouched`` pins the
    locks: name the function, and fail if it stops doing the thing.
    """
    query_service = importlib.import_module(
        "agentclaw.community.core.skill_center.services.skill_query_service"
    )
    legacy_skills = importlib.import_module(
        "agentclaw.community.adapters.http.openapi_v1.deprecated.skills"
    )

    assert hasattr(legacy_skills, "_bot_behind"), (
        "the exempted twins resolve their bot through _bot_behind; without it "
        "they no longer reach the check they are exempted on account of"
    )
    get_source = inspect.getsource(query_service.SkillQueryService.get_local_skill)
    assert "_resolve_local" in get_source, (
        "get_local_skill no longer calls _resolve_local, so _bot_behind "
        "reaches no collaborator check and the four exempted legacy skills "
        "twins are unguarded — the ends of the chain being intact is not enough"
    )

    resolve_source = inspect.getsource(query_service.SkillQueryService._resolve_local)
    assert "_require_view_access" in resolve_source

    source = inspect.getsource(query_service.SkillQueryService._require_view_access)
    assert "_authorize_view_access" in source, (
        "_require_view_access must reach the resolved Bot authorization check"
    )
    source = inspect.getsource(query_service.SkillQueryService._authorize_view_access)
    assert "check_collaborator_permission" in source, (
        "_require_view_access no longer performs a collaborator check, so the "
        "four legacy skills twins exempted in _TWINS_CHECKED_INDEPENDENTLY are "
        "now unguarded — either restore it or migrate them"
    )
    assert "PermissionLevel.MEMBER" in source, (
        "_require_view_access no longer checks at MEMBER; the exemption records "
        "that bar, so re-derive it before changing this"
    )


def test_the_asset_service_check_the_unseamed_surfaces_rely_on_still_exists():
    """The seven ``{skill_id}`` rows moved; their service check deliberately did not.

    Task 8 deleted ``can_manage_bot`` outright, because the hook had exactly one
    caller family and the seam replaced all of it. ``skill_query_service``
    is not that: its two permission sites are reached from three surfaces and
    the seam covers only one of them.

    * ``/openapi/v1/bots/{bot_id}/skills/{skill_id}/…`` — now ``Check(MEMBER)``,
      adjudicated by the seam before the handler runs.
    * The retiring twins in ``deprecated/skills.py``. Their router *is* built
      with ``route_class=PublicAPIRoute``, so a twin does read its own row —
      but its address is ``/openapi/v1/bots/skills/{skill_id}``, with no
      ``{bot_id}`` on the path, so ``Check`` is unassignable there and the
      ``unkeyable`` refusal says so at assembly time. They are the four already
      exempted in ``_TWINS_CHECKED_INDEPENDENTLY``.
    * ``adapters/http/skill_center/skills.py``, mounted at **``/api/skills``** —
      outside ``/openapi/v1`` entirely, governed by no row in this table, and it
      calls ``get_skill`` and ``set_active`` straight through.

    Deleting the check to "finish" the migration would strip authorization from
    the last two. So it stays, and this pins it: the row says the seam is the
    authority for the seven, and this says the other two surfaces still have one
    at the same bar.
    """
    asset_service = importlib.import_module(
        "agentclaw.community.core.skill_center.services.skill_query_service"
    )

    guarded = {
        "_resolve_local": inspect.getsource(
            asset_service.SkillQueryService._resolve_local
        ),
        "_RepoAssetAdapter.resolve": inspect.getsource(
            asset_service._RepoAssetAdapter.resolve
        ),
    }
    for name, source in guarded.items():
        assert "_require_view_access" in source, f"{name} must reach the shared ACL"
        source = inspect.getsource(asset_service.SkillQueryService._require_view_access)
        assert "_authorize_view_access" in source, (
            f"{name} must reach the resolved Bot authorization check"
        )
        source = inspect.getsource(asset_service.SkillQueryService._authorize_view_access)
        assert "check_collaborator_permission" in source, (
            f"{name} no longer performs a collaborator check. The seven "
            "{skill_id} rows are fine — the seam adjudicates them — but the "
            "retiring twins cannot carry a Check at all and /api/skills is not "
            "in this table, so both now reach this code unguarded"
        )
        assert "PermissionLevel.MEMBER" in source, (
            f"{name} no longer checks at MEMBER, which is the bar the seven "
            "migrated rows were derived from; re-derive before changing it"
        )

    legacy_skills = importlib.import_module(
        "agentclaw.community.adapters.http.skill_center.skills"
    )
    assert legacy_skills.router.prefix == "/api/skills", (
        "the legacy skills router moved; if it now lives under /openapi/v1 it "
        "is governed by AUTHORIZATION and this reasoning has to be redone"
    )


def test_the_twin_guard_catches_an_abandoned_twin():
    """Prove the guard can still fire, on a pair that has already migrated.

    A guard is only as good as its ability to fail, and the way this one stops
    being able to is by having nothing left to run over. So both halves are
    staged here rather than assumed: the twin is put *back* to ``INHERITED``
    before the abandoned case is driven, because the real table now has it at
    ``Check`` and reading the guard as firing when it had nothing to catch is
    precisely the false pass this test exists to rule out.

    Then the same pair at a different bar, and finally the state the table
    really holds — which must pass.
    """
    replacement = ("GET", "/openapi/v1/bots/{bot_id}/sessions")
    twin = ("GET", "/openapi/v1/bots/sessions/{bot_id}")
    saved = (AUTHORIZATION[replacement], AUTHORIZATION[twin])
    try:
        AUTHORIZATION[replacement] = Check(PermissionLevel.MEMBER)
        AUTHORIZATION[twin] = INHERITED

        with pytest.raises(AssertionError) as abandoned:
            test_a_retiring_twin_migrates_with_its_replacement()
        assert twin[1] in str(abandoned.value)

        AUTHORIZATION[twin] = Check(PermissionLevel.ADMIN)
        with pytest.raises(AssertionError) as mismatched:
            test_a_retiring_twin_migrates_with_its_replacement()
        assert "different bar" in str(mismatched.value)

        AUTHORIZATION[twin] = Check(PermissionLevel.MEMBER)
        test_a_retiring_twin_migrates_with_its_replacement()
    finally:
        AUTHORIZATION[replacement], AUTHORIZATION[twin] = saved
