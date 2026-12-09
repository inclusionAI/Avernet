"""Authenticated human config replacement by global primary key, with no scope filter."""

from sqlalchemy import select, update

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError,
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_config import (
    require_profile_config_actor,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.ports import (
    ProductProfileConfigRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.profile_config_yaml import (
    decode_config,
)
from agentclaw.community.plugin_api.database import DatabasePlugin

from .product_relational_models import ProductProfileRow


class SqlProductProfileConfigRepository(ProductProfileConfigRepository):
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def replace_config(
        self, profile_id: int, config: str, context: ActorContext
    ) -> None:
        # Keep the trusted human-actor requirement at the capability boundary.
        # This operation intentionally has no admin, owner or scope restriction.
        require_profile_config_actor(context)
        positive_id(profile_id)
        decode_config(config)
        with self._db.transactional_orm_session() as session:
            row = session.execute(
                select(ProductProfileRow.id, ProductProfileRow.execution_engine)
                .where(ProductProfileRow.id == profile_id)
                .with_for_update()
                .execution_options(skip_avernet_tenant_guard=True)
            ).one_or_none()
            if row is None:
                raise ContextCollabNotFoundError("ProductProfile not found")
            if row.execution_engine is not None:
                raise ContextCollabValidationError(
                    "legacy config replacement cannot modify a DSL Profile"
                )
            session.execute(
                update(ProductProfileRow)
                .where(ProductProfileRow.id == profile_id)
                .values(
                    config=config,
                    # Suppress both SQLAlchemy onupdate and MySQL TIMESTAMP
                    # ON UPDATE. Even audit/timestamp columns must not change.
                    gmt_modified=ProductProfileRow.gmt_modified,
                )
                .execution_options(
                    skip_avernet_tenant_guard=True, synchronize_session=False
                )
            )
