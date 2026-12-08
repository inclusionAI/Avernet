"""Additive DSL schema. Explicit installation only, never request-path DDL."""

from sqlalchemy import Column, Integer, BigInteger, Index, String, Text, DateTime
from agentclaw.community.core.base import Base
from agentclaw.community.utils.avernet_tenant_guard import register_avernet_tenant_guard
from ...l4_context_primitives.persistence.models import (
    AutoIncrementBigInteger as ID,
    UnsignedAutoIncrementBigInteger as COLLET_ID,
    _medium_text,
)
from .product_relational_models import axes, exact


class CollaborationTemplateRow(Base):
    __tablename__ = "ac_context_collab_collaboration_template"
    id = Column(ID, primary_key=True, autoincrement=True)
    origin = Column(exact(16), nullable=False)
    owner_product_key = Column(exact(128), nullable=False)
    template_key = Column(exact(128), nullable=False)
    template_version = Column(exact(64), nullable=False)
    name = Column(String(256), nullable=False)
    description = Column(String(2048), nullable=False)
    definition_schema = Column(exact(64), nullable=False)
    dsl_language = Column(exact(64), nullable=False)
    dsl_version = Column(Integer, nullable=False)
    dsl = Column(Text, nullable=False)
    parameter_schema = Column(_medium_text(), nullable=False)
    required_capabilities = Column(_medium_text(), nullable=False)
    definition_digest = Column(exact(64), nullable=False)
    status = Column(exact(32), nullable=False)
    revision = Column(BigInteger, nullable=False)
    creator = Column(String(1024), nullable=False)
    modifier = Column(String(1024), nullable=False)
    env, avernet_tenant, gmt_create, gmt_modified = axes()
    __table_args__ = (
        Index(
            "uk_cc_collab_template_version",
            "avernet_tenant",
            "env",
            "origin",
            "owner_product_key",
            "template_key",
            "template_version",
            unique=True,
        ),
        {
            "mysql_engine": "InnoDB",
            "mysql_charset": "utf8mb4",
            "mysql_collate": "utf8mb4_bin",
        },
    )


class CollaborationDispatchRow(Base):
    __tablename__ = "ac_context_collab_collet_dispatch"
    id = Column(ID, primary_key=True, autoincrement=True)
    dispatch_id = Column(exact(128), nullable=False)
    execution_engine = Column(exact(32), nullable=False)
    collet_id = Column(COLLET_ID, nullable=False)
    collet_rollout_id = Column(ID, nullable=False)
    stage_rollout_id = Column(ID, nullable=False)
    task_id = Column(exact(128), nullable=False)
    attempt_no = Column(Integer, nullable=False)
    status = Column(exact(32), nullable=False)
    handoff_payload = Column(_medium_text(), nullable=False)
    rendered_instruction = Column(_medium_text(), nullable=False)
    payload_digest = Column(exact(64), nullable=False)
    delivery_state = Column(_medium_text(), nullable=False)
    lease_owner = Column(exact(128), nullable=True)
    lease_until = Column(DateTime, nullable=True)
    fence = Column(BigInteger, nullable=False)
    error_info = Column(Text, nullable=False)
    env, avernet_tenant, gmt_create, gmt_modified = axes()
    __table_args__ = (
        Index(
            "uk_cc_dispatch_scope_id",
            "avernet_tenant",
            "env",
            "dispatch_id",
            unique=True,
        ),
        Index(
            "uk_cc_dispatch_task_attempt",
            "avernet_tenant",
            "env",
            "task_id",
            "attempt_no",
            unique=True,
        ),
        Index(
            "idx_cc_dispatch_stage", "avernet_tenant", "env", "stage_rollout_id", "id"
        ),
        Index(
            "idx_cc_dispatch_claim",
            "avernet_tenant",
            "env",
            "status",
            "lease_until",
            "id",
        ),
        {
            "mysql_engine": "InnoDB",
            "mysql_charset": "utf8mb4",
            "mysql_collate": "utf8mb4_bin",
        },
    )


for model in (CollaborationTemplateRow, CollaborationDispatchRow):
    register_avernet_tenant_guard(model)
# Column comments are also emitted by the explicit MySQL migration.
COMMENTS = {
    "origin": "Template source: system or product_custom",
    "owner_product_key": "Empty for system; authorized product key for product_custom",
    "template_version": "Immutable exact template version; never latest",
    "execution_engine": "Independent execution authority: collaboration_dsl_v1",
    "collet_id": "Owning Collet primary key; unsigned to match its authority",
    "attempt_no": "Per-Task attempt ordinal including first execution, starting at 1",
    "handoff_payload": "Versioned immutable L4 TaskHandoffPayload JSON",
    "delivery_state": "Versioned member delivery identities, real routes and receipts",
    "payload_digest": "SHA256 of the canonical immutable handoff",
    "fence": "Monotonic claim token; stale provider results cannot advance replacements",
    "lease_until": "Claim expiry; expiration alone never authorizes resend",
    "definition_digest": "SHA256 of the complete canonical template definition",
}
for model in (CollaborationTemplateRow, CollaborationDispatchRow):
    for column in model.__table__.columns:
        column.comment = COMMENTS.get(
            column.name, "Collaboration " + column.name.replace("_", " ")
        )
DSL_TABLES = (CollaborationTemplateRow.__table__, CollaborationDispatchRow.__table__)
