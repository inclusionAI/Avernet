"""Task admission uses the same local identities as legacy Relay, not its fallback."""

import pytest
from injector import Injector

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
    CandidateScopePolicy,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
    INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
    TASK_BUSINESS_CANDIDATE_HOOK,
    InitiatorBotSpaceCandidateScopeHook,
    TaskCandidateScopeHook,
)
from agentclaw.community.core.task.domain.models import BotCandidate
from agentclaw.community.core.task.task_center.duty_candidate_catalog import (
    duty_candidates,
    task_duty_names,
)
from agentclaw.community.core.task.task_center.task_service_relay import (
    TaskServiceRelayMixin,
)
from agentclaw.community.di.modules.task.todo_platform_auto import (
    TodoPlatformAutoModule,
)


PROD = (
    ("20260407_025zmn4f:378611", "RIskProfilePlus BOT"),
    ("20260403_wb2jcaof:328947", "UCT2.0值班助手"),
    ("20260525_civbnttp:453718", "aliuct值班助手"),
    ("20260407_jmg31orw:152819", "FeaturePro"),
    ("20260415_w7wokfyw:323749", "处罚中心官方答疑助手"),
    ("20260724_tilcdwii:272477", "yofa-agent"),
)
PRE = (
    ("20261020_xa4pi64f:146836", "RiskProfilePlus-任务分身"),
    ("20261014_dpv2dfuk:35983", "UCT20值班助手"),
    ("20261014_im6mcv40:35983", "aliuct值班助手"),
    ("20261014_fnr8p3xe:35983", "FeaturePro"),
)
ENTRY = "alisd:entry"


class Bots:
    def __init__(self):
        self.entrant = {"status": "ACTIVE", "space_id": "space", "bot_name": "Alisd"}
        self.members = [ENTRY, "other:member", *(item[0] for item in PROD + PRE)]

    def get_by_id_and_entity(self, bot_id, entity_id):
        assert f"{bot_id}:{entity_id}" == ENTRY
        return self.entrant

    def list_by_conditions(self, *, space_id, status, page, page_size):
        assert (space_id, status, page) == ("space", "ACTIVE", 1)
        return len(self.members), [
            {"id": i, "bot_id": bot, "entity_id": entity}
            for i, (bot, entity) in enumerate(uuid.split(":") for uuid in self.members)
        ]


def resolve(hook):
    return hook.resolve(
        ENTRY, initiator_type="system", initiator_id="product-runtime-ingress"
    )


@pytest.mark.parametrize(("environment", "expected"), [("prod", PROD), ("pre", PRE)])
def test_canonical_task_names_and_local_relay_names(environment, expected, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", environment)
    legacy = duty_candidates(environment)
    assert tuple((item.bot_id, item.name) for item in legacy) == expected
    fallback = TaskServiceRelayMixin()._temporary_duty_fallback
    assert fallback([]) == ([], "search_empty", 0)
    assert fallback([], retrieval_failed=True) == ([], "search_failed", 0)
    other = BotCandidate("other:member", "other")
    hit = BotCandidate(legacy[0].bot_id, "retrieved name", score=0.8)
    assert fallback([other, hit]) == ([hit], "search", 0)
    assert fallback([other]) == (list(legacy), "search_plus_fallback", len(legacy))

    hook = TaskCandidateScopeHook(Bots(), environment)
    scope = resolve(hook)
    assert set(scope.bot_ids) == {ENTRY, *(row[0] for row in expected)}
    for uuid, name in expected:
        assert hook.resolve_target(ENTRY, {"bot_name": name}, scope) == uuid
        assert hook.resolve_target(ENTRY, {"bot_id": uuid}, scope) == uuid
    assert hook.resolve_target(ENTRY, {"bot_name": "Alisd"}, scope) == ENTRY
    assert hook.resolve_target(ENTRY, {"bot_id": ENTRY}, scope) == ENTRY


@pytest.mark.parametrize("environment", ["dev", "", "unknown"])
def test_missing_directory_does_not_enable_entrant_only_or_public(environment):
    assert not task_duty_names(environment)
    with pytest.raises(Invalid):
        resolve(TaskCandidateScopeHook(Bots(), environment))


@pytest.mark.parametrize(
    "selector",
    [
        {"bot_name": "处罚中心官方答疑助手"},
        {"bot_name": "yofa-agent"},
        {"bot_name": "UCT2.0值班助手"},
        {"bot_name": "RIskProfilePlus BOT"},
        {"bot_name": "UCT2.0 值班助手"},
        {"bot_name": "aliuct 值班助手"},
        {"bot_name": "RiskProfilePlus BOT"},
        {"bot_name": "featurepro"},
        {"bot_id": PROD[0][0]},
        {"bot_id": "other:member"},
        {"bot_id": PRE[0][0].split(":")[0]},
        {"bot_key": "uct2"},
        {},
        {"bot_id": ENTRY, "bot_name": "Alisd"},
    ],
)
def test_pre_rejects_noncanonical_ambiguous_or_out_of_scope_targets(selector):
    hook = TaskCandidateScopeHook(Bots(), "pre")
    with pytest.raises(Invalid):
        hook.resolve_target(ENTRY, selector, resolve(hook))


@pytest.mark.parametrize(
    "name", ["FeaturePro", "yofa-agent", "UCT20值班助手", "UCT2.0值班助手"]
)
def test_entrant_cannot_shadow_existing_or_missing_duty_name(name):
    bots = Bots()
    bots.entrant["bot_name"] = name
    hook = TaskCandidateScopeHook(bots, "pre")
    scope = resolve(hook)
    with pytest.raises(Invalid):
        hook.resolve_target(ENTRY, {"bot_name": name}, scope)
    assert hook.resolve_target(ENTRY, {"bot_id": PRE[3][0]}, scope) == PRE[3][0]


def test_live_membership_and_entrant_rechecked_without_public_fallback():
    bots = Bots()
    hook = TaskCandidateScopeHook(bots, "pre")
    assert PRE[0][0] in resolve(hook).bot_ids
    bots.members.remove(PRE[0][0])
    with pytest.raises(Invalid):
        hook.resolve_target(ENTRY, {"bot_name": PRE[0][1]}, resolve(hook))
    bots.members = ["other:member"]
    with pytest.raises(Invalid):
        resolve(hook)
    bots.members = [ENTRY]
    bots.entrant["space_id"] = None
    with pytest.raises(Invalid):
        resolve(hook)
    bots.entrant["status"] = "DISABLED"
    with pytest.raises(Invalid):
        resolve(hook)
    with pytest.raises(Invalid):
        hook.resolve_target(ENTRY, {"bot_id": ENTRY}, CandidateScope("public"))


def test_di_keeps_durable_scope_installed_independent_of_new_admission(monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "prepub")
    injector = Injector([TodoPlatformAutoModule()])
    injector.binder.bind(BotRepository, to=Bots())
    hooks = injector.get(CandidateScopePolicy).hooks
    ordinary = hooks[INITIATOR_BOT_SPACE_CANDIDATE_HOOK]
    task = hooks[TASK_BUSINESS_CANDIDATE_HOOK]
    assert "other:member" in resolve(ordinary).bot_ids
    scope = resolve(task)
    assert "other:member" not in scope.bot_ids
    assert task.resolve_target(ENTRY, {"bot_name": "FeaturePro"}, scope) == PRE[3][0]


def test_space_target_is_unique_exact_and_in_scope():
    from unittest.mock import Mock

    bots = Mock()
    bots.get_by_id_and_entity.return_value = {"status": "ACTIVE", "space_id": "space"}
    hook = InitiatorBotSpaceCandidateScopeHook(bots)
    scope = CandidateScope("allowlist", ("a:1", "b:2"))
    row = {"bot_id": "a", "entity_id": "1", "bot_name": "Example"}
    bots.list_by_conditions.return_value = (1, [row])
    assert hook.resolve_target(ENTRY, {"bot_name": "Example"}, scope) == "a:1"
    assert hook.resolve_target(ENTRY, {"bot_id": "b:2"}, scope) == "b:2"
    for bad in ({"bot_name": "example"}, {"bot_id": "a:2"}):
        with pytest.raises(Invalid):
            hook.resolve_target(ENTRY, bad, scope)
    bots.list_by_conditions.return_value = (2, [row, dict(row, bot_id="b", entity_id="2")])
    with pytest.raises(Invalid):
        hook.resolve_target(ENTRY, {"bot_name": "Example"}, scope)
