"""get_binding_by_sandbox_id 真实 SQLite 反查测试。

覆盖按无端口基串反查设备绑定的语义：双存储格式命中、部分串拒绝、
非 ACTIVE 排除、多行取最新，以及谓词不含前导通配 %。
"""

from __future__ import annotations

import pytest

# 导入 ORM 模型以填充 Base.metadata，供 create_all 建表。
import secbaas.community.core.repository.device  # noqa: F401
import secbaas.community.core.repository.device_binding._orm_model  # noqa: F401
from secbaas.community.core.database import DatabaseManager
from secbaas.community.core.repository.device_binding import (
    DeviceBindingRepository,
)
from secbaas.community.core.repository.device_binding._orm_repository import (
    OrmDeviceBindingRepository,
)
from secbaas.community.plugins.database.sqlite.sqlite_orm import SqliteOrmPlugin


@pytest.fixture
def db() -> DatabaseManager:
    plugin = SqliteOrmPlugin("sqlite:///:memory:")
    plugin.create_all()
    # ac_entity_device_binding 由 AgentClaw 侧建表，插件不归属；本测试自行建表。
    # SQLite 的 BIGINT 主键不支持自增，须与插件同款压成 Integer。
    from sqlalchemy import Integer

    from secbaas.community.core.repository.device import DeviceModel
    from secbaas.community.core.repository.device_binding._orm_model import (
        DeviceBindingModel,
    )
    from secbaas.community.spi.database import Base

    tables = [DeviceModel.__table__, DeviceBindingModel.__table__]
    for table in tables:
        for col in table.primary_key.columns.values():
            if str(col.type).upper() == "BIGINT":
                col.type = Integer()
    with plugin._sync_engine.begin() as connection:
        Base.metadata.create_all(connection, tables=tables)
    mgr = DatabaseManager()
    mgr.init_plugin(plugin)
    return mgr


@pytest.fixture
def repo(db: DatabaseManager) -> OrmDeviceBindingRepository:
    return OrmDeviceBindingRepository(database=db)


def _insert(
    repo: DeviceBindingRepository,
    *,
    sandbox_id: str,
    status: str = "ACTIVE",
    device_id: str,
) -> int:
    return repo.insert_binding(
        entity_id="entity-it",
        entity_type="bot",
        device_id=device_id,
        device_provider="arca",
        env="prod",
        device_props={"sandbox_id": sandbox_id, "bolt_id": f"blt-{device_id}"},
        status=status,
        apply_reason="it",
        applied_by="tester",
    )


def test_matches_port_suffix_storage(repo: OrmDeviceBindingRepository):
    """'<base>@<port>' 存储按无端口基串命中。"""
    base = "sbx-port-1"
    _insert(repo, sandbox_id=f"{base}@8080", device_id="dev-1")

    record = repo.get_binding_by_sandbox_id(sandbox_id=base)
    assert record is not None
    assert record.device_props["sandbox_id"] == f"{base}@8080"


def test_matches_bare_storage(repo: OrmDeviceBindingRepository):
    """裸 '<base>' 存储同样命中。"""
    base = "sbx-bare-1"
    _insert(repo, sandbox_id=base, device_id="dev-2")

    record = repo.get_binding_by_sandbox_id(sandbox_id=base)
    assert record is not None
    assert record.device_props["sandbox_id"] == base


def test_rejects_partial_base(repo: OrmDeviceBindingRepository):
    """部分串/前缀串不得命中（旧前导通配 LIKE 语义在此必须收紧）。"""
    base = "sbx-partial"
    _insert(repo, sandbox_id=f"{base}1x@0", device_id="dev-3")

    assert repo.get_binding_by_sandbox_id(sandbox_id=base) is None
    # 既是存储值的严格前缀、又不是完整基串的串也不得命中
    assert repo.get_binding_by_sandbox_id(sandbox_id=f"{base}1") is None


def test_skips_non_active_rows(repo: OrmDeviceBindingRepository):
    """仅 RELEASED/PENDING 行存在时返回 None。"""
    base = "sbx-released"
    _insert(
        repo,
        sandbox_id=f"{base}@0",
        status="RELEASED",
        device_id="dev-4",
    )
    _insert(
        repo,
        sandbox_id=f"{base}@1",
        status="PENDING",
        device_id="dev-5",
    )

    assert repo.get_binding_by_sandbox_id(sandbox_id=base) is None


def test_prefers_newest_active_row(repo: OrmDeviceBindingRepository):
    """同一基串多条 ACTIVE 时取 id 最大（最新）一条。"""
    base = "sbx-newest"
    older_id = _insert(repo, sandbox_id=f"{base}@80", device_id="dev-6")
    newer_id = _insert(repo, sandbox_id=f"{base}@81", device_id="dev-7")
    assert newer_id > older_id

    record = repo.get_binding_by_sandbox_id(sandbox_id=base)
    assert record is not None
    assert record.id == newer_id


def test_missing_sandbox_id_path_is_isolated(repo: OrmDeviceBindingRepository):
    """没有 sandbox_id 的绑定不得因 LIKE 'base@%' 意外命中。"""
    _insert(repo, sandbox_id="", device_id="dev-8")

    assert repo.get_binding_by_sandbox_id(sandbox_id="sbx") is None
