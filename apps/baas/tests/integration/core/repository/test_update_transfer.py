"""UPDATE retries must keep one visible bot and all of its devices."""

from contextlib import ExitStack
from uuid import uuid4

import pytest

from secbaas.community.core.utils.env_utils import get_current_env

pytestmark = pytest.mark.integration


@pytest.fixture
def cleanup():
    # The repository suite's db_transaction fixture does not roll back writes.
    with ExitStack() as stack:
        yield stack.callback


@pytest.mark.parametrize(
    "case",
    [
        "retry",
        "STOPPED",
        "FAILED",
        "DESTROYING",
        "STOPPING",
        "replaced_device",
        "new_pending",
        "wrong_uuid",
        "wrong_target",
        "wrong_tenant",
        "wrong_env",
        "stale_rels",
        "RELEASED",
        "REVOKED",
        "REJECTED",
        "unbound",
    ],
)
def test_update_transfer_after_cleanup(
    bot_repository, bot_device_rel_repository, publish_repository, cleanup, case
):
    tenant, env = uuid4().hex, get_current_env()
    bot_uuid = uuid4().hex
    scope = dict(tenant=tenant, env=env, domain="test", modifier="test")
    fields = dict(**scope, creator="test")
    source_status = (
        case if case in {"STOPPED", "FAILED", "DESTROYING", "STOPPING"} else "ACTIVE"
    )
    old = bot_repository.insert_bot(
        **fields, name="old", bot_uuid=bot_uuid, status=source_status, replica_desired=6
    )
    audit = dict(tenant=tenant, env=env, modifier="test")
    cleanup(bot_repository.soft_delete, bot_id=old, **audit)
    cleanup(bot_device_rel_repository.soft_delete_by_bot_id, bot_id=old, **audit)
    target_tenant = uuid4().hex if case == "wrong_tenant" else tenant
    target_env = "other" if case == "wrong_env" else env
    new = bot_repository.insert_bot(
        **{**fields, "tenant": target_tenant, "env": target_env},
        name="clone",
        bot_uuid=uuid4().hex if case == "wrong_uuid" else bot_uuid,
        status="RELEASED" if case == "RELEASED" else "PENDING",
        replica_desired=6,
    )
    target_scope = dict(tenant=target_tenant, env=target_env, modifier="test")
    cleanup(bot_repository.soft_delete, bot_id=new, **target_scope)
    cleanup(bot_device_rel_repository.soft_delete_by_bot_id, bot_id=new, **audit)
    devices = [uuid4().hex for _ in range(6)]
    for device in devices:
        bot_device_rel_repository.insert_rel(**fields, bot_id=old, device_uuid=device)

    status = case if case in {"REVOKED", "REJECTED"} else "ACTIVE"
    publish = publish_repository.insert_publish(
        **fields,
        bot_id=old,
        publish_type="UPDATE",
        status=status,
        extra_config={"target_bot_id": new + 1 if case == "wrong_target" else new},
    )
    cleanup(publish_repository.soft_delete, publish_id=publish, **audit)
    bot_repository.soft_delete(bot_id=new, **target_scope)
    if case == "new_pending":
        sibling = bot_repository.insert_bot(
            **fields, name="later", bot_uuid=bot_uuid, status="PENDING"
        )
        cleanup(bot_repository.soft_delete, bot_id=sibling, **audit)

    args = dict(**scope, old_bot_id=old, new_bot_id=new, device_uuids=devices)
    if case == "stale_rels":
        args["device_uuids"] = devices[:-1]
    if case == "replaced_device":
        args["device_uuids"] = [*devices[:-1], uuid4().hex]
    if case != "unbound":
        args["publish_id"] = publish
    succeeds = case in {"retry", "STOPPED", "FAILED"}
    if succeeds:
        bot_repository.complete_update_transfer(**args)
        retired = bot_repository.get_by_id_including_deleted(old, tenant, env)
        assert (retired.status, retired.is_deleted) == ("RELEASED", old)
        assert len(bot_repository.list_by_bot_uuid(bot_uuid, tenant, env)) == 1
        status = "SUCCESS"
        with pytest.raises(RuntimeError):
            bot_repository.complete_update_transfer(**args)
    else:
        with pytest.raises(RuntimeError):
            bot_repository.complete_update_transfer(**args)
        assert bot_repository.get_by_id(new, target_tenant, target_env) is None
        if case == "new_pending":
            assert bot_repository.get_by_id(sibling, tenant, env).status == "PENDING"

    owner, other = (new, old) if succeeds else (old, new)
    visible = bot_repository.get_by_bot_uuid(
        bot_uuid, tenant, env, "ACTIVE" if succeeds else source_status
    )
    assert (visible.id, visible.replica_desired) == (owner, 6)
    rels = bot_device_rel_repository.list_by_bot_id(owner, tenant, env)
    assert sorted(rel.device_uuid for rel in rels) == sorted(devices)
    assert bot_device_rel_repository.list_by_bot_id(other, tenant, env) == []
    assert publish_repository.get_by_id(publish, tenant, env).status == status
