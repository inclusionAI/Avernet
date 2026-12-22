"""Product-side ownership, projection watermark and durable Entry notification."""

from sqlalchemy import TIMESTAMP, BigInteger, Boolean, Column, Index, Integer, func
from sqlalchemy.dialects import mysql

from agentclaw.community.core.base import Base
from agentclaw.community.utils.avernet_tenant_guard import register_avernet_tenant_guard
from .models import AutoIncrementBigInteger, _binary_string


class TaskColletBinding(Base):
    __tablename__ = "task_collet_binding"
    id = Column(
        AutoIncrementBigInteger,
        primary_key=True,
        autoincrement=True,
        comment="自增主键",
    )
    avernet_tenant = Column(
        _binary_string(64),
        nullable=False,
        server_default="teamclaw",
        comment="数据隔离租户标识",
    )
    env = Column(_binary_string(32), nullable=False, comment="运行环境")
    executor_app = Column(
        _binary_string(32), nullable=False, comment="负责任务执行与状态同步的应用标识"
    )
    task_id = Column(
        _binary_string(128), nullable=False, comment="用户目标对应的产品任务ID"
    )
    round_no = Column(Integer, nullable=False, comment="任务执行轮次，从1开始")
    request_key = Column(
        _binary_string(64), nullable=False, comment="任务登记请求的幂等键"
    )
    intent_digest = Column(
        _binary_string(64),
        nullable=False,
        comment="登记意图摘要，用于校验重复请求的一致性",
    )
    collet_id = Column(
        BigInteger().with_variant(mysql.BIGINT(unsigned=True), "mysql"),
        nullable=True,
        comment="协作执行实例ID，实例创建前为空",
    )
    revision = Column(
        BigInteger,
        nullable=False,
        default=0,
        comment="已同步至任务图的协作执行实例版本号",
    )
    active = Column(Boolean, nullable=False, default=True, comment="是否为当前有效绑定")
    wake_key = Column(_binary_string(64), comment="原会话唤醒消息的幂等键")
    wake_sent = Column(
        Boolean, nullable=False, default=False, comment="原会话唤醒消息是否已成功投递"
    )
    lease_until = Column(
        BigInteger,
        nullable=False,
        default=0,
        comment="唤醒投递租约到期时间，Unix秒时间戳，0表示无租约",
    )
    gmt_create = Column(
        TIMESTAMP, nullable=False, server_default=func.now(), comment="记录创建时间"
    )
    gmt_modify = Column(
        TIMESTAMP,
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
        comment="记录最后修改时间",
    )
    __table_args__ = (
        Index(
            "uk_task_collet_request",
            "avernet_tenant",
            "env",
            "request_key",
            unique=True,
        ),
        Index(
            "uk_task_collet_owner", "avernet_tenant", "env", "collet_id", unique=True
        ),
        Index("uk_task_collet_round", "task_id", "round_no", unique=True),
        Index(
            "idx_task_collet_active",
            "avernet_tenant",
            "env",
            "executor_app",
            "active",
            "id",
        ),
        {"comment": "产品任务与协作执行实例绑定表"},
    )


register_avernet_tenant_guard(TaskColletBinding)
