"""CLI bundle defaults and optional signer overlay wiring."""

from injector import Module, provider, singleton

from agentclaw.community.core.acli_clis.bundle_packer import CliBundlePacker
from agentclaw.community.core.repository.implementations.skill_center.cli_bundle import (
    CliBundleRepository,
)
from agentclaw.community.core.repository.protocols.cli_bundle import (
    CliBundleRepositoryProtocol,
)
from agentclaw.community.di import DeployProfile, build_injector
from agentclaw.community.plugin_api.object_storage import CliBundleUrlSignerProtocol

PACK_ARGS = dict(
    device_affinity="stage-owner-affinity",
    bot_uuid="draft-runtime",
    tenant="default",
    env="test",
    bot_pk=4,
    stage="draft",
    platform_key="linux-amd64",
    cli_codes=["item"],
)


def test_default_cli_bundle_packer_skips_legacy_storage(test_injector):
    packer = test_injector.get(CliBundlePacker)
    assert test_injector.get(CliBundlePacker) is packer
    assert test_injector.get(CliBundleRepositoryProtocol) is test_injector.get(
        CliBundleRepository
    )
    assert packer.pack_for_publish(**PACK_ARGS).status == "unsupported"


def test_deployment_can_supply_a_container_reachable_signer():
    class Signer:
        def sign_get_url(self, key, expires=300):
            return "https://objects.example.test/download"

        def sign_put_url(self, key, **kwargs):
            raise AssertionError("the unstubbed command must fail first")

        def object_exists(self, key):
            return False

    class Overlay(Module):
        @singleton
        @provider
        def cli_bundle_signer(self) -> CliBundleUrlSignerProtocol:
            return Signer()

    injector = build_injector(profile=DeployProfile.detect(), extra_modules=[Overlay()])
    assert isinstance(injector.get(CliBundleUrlSignerProtocol), Signer)
    assert (
        injector.get(CliBundlePacker).pack_for_publish(**PACK_ARGS).status == "failed"
    )
