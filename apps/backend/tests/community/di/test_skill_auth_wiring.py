"""Bot-scoped Skill authorization must use the same ACL as capability writes."""

from agentclaw.community.api.skill_auth_service import SkillAuthServiceProtocol
from agentclaw.community.core.skill_center.authorization_hook import BotCapabilityAuthorizationHookProtocol
from agentclaw.community.di import DeployProfile, build_injector


def test_skill_auth_resolves_the_capability_acl():
    injector = build_injector(profile=DeployProfile.TEST)
    service = injector.get(SkillAuthServiceProtocol)
    assert service._authorization is injector.get(BotCapabilityAuthorizationHookProtocol)
