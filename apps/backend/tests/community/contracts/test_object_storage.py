"""Rule 25 conformance — ObjectStoragePlugin.

Consumer under test: ``SkillPublishService._upload_zip_file``
(core/skill_center/services/skill_publish_service.py:446). It reads a
ZIP, calls ``ObjectStoragePlugin.put_object`` and ``.sign_url``, and
returns the signed URL. The local impl ``MockObjectStoragePlugin`` is
MagicMock-backed, so we can both observe the calls and assert the
returned URL is the one the mock produced.

Plugin-hit assertion: ``put_object`` and ``sign_url`` mocks must record
the call. A consumer bypassing the plugin would never trigger them.
"""

from __future__ import annotations

import pytest
from injector import singleton

from agentclaw.community.core.skill_center.canonical_center_store import (
    CanonicalCenterStoreConfig,
    CanonicalCenterVersion,
    CanonicalCenterVersionIdentity,
)
from agentclaw.community.core.skill_center.services.canonical_center_store import (
    OssCanonicalCenterVersionStore,
)
from agentclaw.community.core.skill_center.draft_content import (
    DraftContentStore,
    DraftContentStoreConfig,
    DraftContentStoreError,
    DraftContentStoreErrorCode,
    DraftRevisionIdentity,
)
from agentclaw.community.core.skill_center.services.draft_content_store import (
    OssDraftContentStore,
)
from agentclaw.community.core.skill_center.services.skill_publish_service import (
    SkillPublishService,
)
from agentclaw.community.core.skill_center.services.skill_parser import SkillParser
from agentclaw.community.core.skill_center.skill_package import SkillPackageValidator
from agentclaw.community.plugin_api.object_storage import (
    ImmutableObjectStorageCapability,
    ObjectCreateResult,
    ObjectReadResult,
    ObjectReadStatus,
    ObjectStoragePlugin,
)


def test_upload_zip_routes_through_oss_storage_plugin(world, tmp_path) -> None:
    zip_path = tmp_path / "skill.zip"
    zip_path.write_bytes(b"PK\x03\x04 fake-zip-bytes")

    svc = world.get(SkillPublishService)
    skill = {"name": "demo_skill", "version": "1.0.0"}

    signed = svc._upload_zip_file(skill, str(zip_path))

    oss = world.get(ObjectStoragePlugin)
    # Plugin-hit assertions on the MagicMock-backed local impl.
    oss.put_object.assert_called_once()
    oss.sign_url.assert_called_once()
    # The signed URL the consumer returned came from the plugin's mock.
    assert signed.startswith("mock://")


def test_community_column_binds_contract_shaped_object_storage(community_world) -> None:
    # The default community impl is the filesystem store, which writes under a
    # data root — running the writing consumer against the shared community_world
    # would touch the filesystem, so the real put/sign behavior is covered by the
    # plugin unit tests (temp roots). Here we pin that the community column wires
    # a contract-shaped impl: the default backend, structurally an
    # ObjectStoragePlugin.
    from agentclaw.community.plugins.community.object_storage import (
        CommunityFsObjectStorage,
    )

    oss = community_world.get(ObjectStoragePlugin)
    assert isinstance(oss, CommunityFsObjectStorage)
    assert isinstance(oss, ImmutableObjectStorageCapability)


def test_canonical_store_consumer_hits_immutable_object_capability(world) -> None:
    version = CanonicalCenterVersion.from_files(
        CanonicalCenterVersionIdentity(
            skill_uuid="11111111-1111-4111-8111-111111111111",
            sc_version_number="7",
        ),
        {"SKILL.md": b"---\nname: demo\ndescription: Demo\n---\n"},
    )
    objects = world.get(ObjectStoragePlugin)
    written: dict[str, bytes] = {}

    def create_once(key: str, content: bytes | str) -> ObjectCreateResult:
        raw = content.encode() if isinstance(content, str) else content
        if key in written:
            return ObjectCreateResult.ALREADY_EXISTS
        written[key] = raw
        return ObjectCreateResult.CREATED

    objects.create_object_if_absent.side_effect = create_once

    def read_written(key: str) -> ObjectReadResult:
        if key not in written:
            return ObjectReadResult(ObjectReadStatus.NOT_FOUND)
        return ObjectReadResult(ObjectReadStatus.FOUND, written[key])

    objects.read_object.side_effect = read_written
    store = OssCanonicalCenterVersionStore(
        object_storage=objects,
        config=CanonicalCenterStoreConfig(),
    )

    ref = store.write_version(version)

    assert ref.identity == version.identity
    assert objects.create_object_if_absent.call_count == 3
    assert objects.read_object.call_count == 2


def _draft_consumer(world):
    validator = SkillPackageValidator(SkillParser())
    package = validator.validate_directory(
        [
            (
                "draft/SKILL.md",
                b"---\nname: draft\ndescription: Draft\n---\n",
            )
        ]
    )
    objects = world.get(ObjectStoragePlugin)
    world.injector.binder.bind(
        DraftContentStore,
        to=OssDraftContentStore(
            object_storage=objects,
            package_validator=validator,
            config=DraftContentStoreConfig(),
        ),
        scope=singleton,
    )
    return world.get(DraftContentStore), objects, package


def test_immutable_draft_consumer_uses_atomic_object_contract(world) -> None:
    store, objects, package = _draft_consumer(world)
    objects.create_object_if_absent.return_value = ObjectCreateResult.CREATED
    objects.read_object.return_value = ObjectReadResult(
        ObjectReadStatus.FOUND, package.canonical_zip
    )

    store.write_revision(
        DraftRevisionIdentity(
            tenant="tenant",
            env="pre",
            skill_uuid="11111111-1111-4111-8111-111111111111",
            target_version=1,
            revision_id="22222222-2222-4222-8222-222222222222",
        ),
        package,
    )

    objects.create_object_if_absent.assert_called_once()
    objects.read_object.assert_called_once()


def test_immutable_draft_consumer_propagates_atomic_create_failure(world) -> None:
    store, objects, package = _draft_consumer(world)
    objects.create_object_if_absent.return_value = ObjectCreateResult.FAILED

    with pytest.raises(DraftContentStoreError) as error:
        store.write_revision(
            DraftRevisionIdentity(
                tenant="tenant",
                env="pre",
                skill_uuid="11111111-1111-4111-8111-111111111111",
                target_version=1,
                revision_id="22222222-2222-4222-8222-222222222222",
            ),
            package,
        )

    assert error.value.code is DraftContentStoreErrorCode.WRITE_FAILED
    objects.create_object_if_absent.assert_called_once()
    objects.read_object.assert_not_called()


def test_bundle_signer_wraps_put_signing_and_falls_back_to_etag():
    from unittest.mock import Mock

    from agentclaw.community.plugin_api.object_storage import ObjectPresignPutCapability
    from agentclaw.community.plugins.cli_bundle import StorageCliBundleSigner

    class PutOnly:
        sign_put_url = Mock(return_value="https://objects.example.test/put")
        sign_url = Mock(return_value="https://objects.example.test/get")
        get_etag = Mock(side_effect=[None, "opaque-etag"])

    storage = PutOnly()
    signer = StorageCliBundleSigner(storage)
    assert not isinstance(storage, ObjectPresignPutCapability)
    assert isinstance(signer, ObjectPresignPutCapability)
    assert signer.supports_put is True

    key = "cli-bundles/test/12/example.tar.gz"
    assert signer.sign_get_url(key, expires=300).endswith("/get")
    assert signer.sign_put_url(key, content_md5="1B2M2Y8AsgTpgAmY7PhCfg==").endswith("/put")
    storage.sign_url.assert_called_once_with(key, expires=300)
    storage.sign_put_url.assert_called_once_with(
        key, expires=300, content_type="application/gzip",
        content_md5="1B2M2Y8AsgTpgAmY7PhCfg==", forbid_overwrite=True,
    )
    assert signer.object_exists(key) is False
    assert signer.object_exists(key) is True


def test_legacy_store_contract_does_not_require_signed_put(community_world):
    from agentclaw.community.plugin_api.object_storage import ObjectPresignPutCapability

    storage = community_world.get(ObjectStoragePlugin)
    assert isinstance(storage, ObjectStoragePlugin)
    assert not isinstance(storage, ObjectPresignPutCapability)
