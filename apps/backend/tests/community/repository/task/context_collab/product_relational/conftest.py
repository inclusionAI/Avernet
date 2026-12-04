"""Real SQLite with FK checking enabled; the five business tables define no FKs."""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from agentclaw.community.core.base import Base
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.product_runtime import (
    OwnerProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_publication import (
    ProfilePublisherAllowlist,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.profile_use import (
    DenyProductProfileUse,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.service import (
    ColletHarness,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    RolloutRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_harness import (
    SqlColletHarnessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    BUSINESS_TABLES,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_repository import (
    SqlProductBusinessRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    default_composition,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.task.task_config.orm import TaskConfigModel
from agentclaw.community.core.task.task_config.repository import TaskConfigRepository
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.env_utils import get_current_env
from injector import Injector
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    HarnessBot,
)
from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeSender,
    LiveBots,
)

STAGES = """stages:
  - name: z_design
    candidates: [{type: bot, uuid: worker}]
    depends_on: []
    acceptance: {condition: design accepted}
  - name: a_build
    candidates: [{type: bot, uuid: worker}]
    depends_on: [z_design]
    acceptance: {condition: tests pass}
"""


class DB:
    def __init__(self, engine):
        self.factory = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def transactional_orm_session(self):
        with self.factory() as session:
            try:
                yield session
                session.commit()
            except BaseException:
                session.rollback()
                raise

    orm_session = transactional_orm_session


class UseGrant:
    def __init__(self):
        self.calls = []

    def check_use(self, profile_id, context):
        self.calls.append((profile_id, context))


@pytest.fixture
def business(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'business.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )

    @event.listens_for(engine, "connect")
    def sqlite_setup(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine, tables=BUSINESS_TABLES)
    db, grant = DB(engine), UseGrant()
    owner = ActorContext(PrincipalRef("human", "creator"), "test")
    publisher = ProfilePublisherAllowlist((owner.actor,))
    repo = SqlProductBusinessRepository(
        db, publisher, grant, OwnerProductRuntimeAuthorization()
    )
    result = SimpleNamespace(
        engine=engine,
        db=db,
        grant=grant,
        owner=owner,
        publisher=publisher,
        repo=repo,
        stages=STAGES,
        composition=default_composition(),
        denied=SqlProductBusinessRepository(
            db, publisher, DenyProductProfileUse(), OwnerProductRuntimeAuthorization()
        ),
    )
    yield result
    engine.dispose()


@pytest.fixture
def online(business):
    h = business
    h.profile = h.repo.create_profile(
        "coding", h.composition, h.stages, h.owner, description="配置描述"
    )
    return h


@pytest.fixture
def replanning_configs(business):
    TaskConfigModel.__table__.create(business.engine)
    repository = TaskConfigRepository(business.db)
    repository.upsert(
        env=get_current_env(),
        config_name="to_do_task_re_plan_bot",
        config_type="single_string",
        config_value=json.dumps("todo-planner"),
    )
    return repository


@pytest_asyncio.fixture
async def supervised(business, replanning_configs):
    h = business
    h.bot = HarnessBot("z_design", ("z_design", "a_build"), action="DO_NOTHING")
    h.injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    for port, value in (
        (NotifyMessagesProvider, FakeSender()),
        (DatabasePlugin, h.db),
        (BotRepository, LiveBots()),
        (TaskConfigRepositoryProtocol, replanning_configs),
        (OpenApiBotDeliveryPort, h.bot),
    ):
        h.injector.binder.bind(port, to=value)
    h.products = h.injector.get(ProductProfileServiceProtocol)
    h.adapter = h.injector.get(RolloutRepository)
    with actor_context_scope(h.owner):
        profile = await h.products.create_product_profile("harness-test", h.stages)
        h.collet = await h.products.create_product_collet(profile.id, "test task")
        h.rollout = h.adapter.get_collet(h.collet.id).current()
    h.profile = profile
    h.store = SqlColletHarnessRepository(h.repo)
    h.calls = []

    async def interactive(*args):
        h.calls.append((args, current_actor_context()))
        return await h.products.interactive(*args)

    h.interactive = AsyncMock(side_effect=interactive)
    h.harness = ColletHarness(
        h.store, SimpleNamespace(interactive=h.interactive), h.bot, clock=lambda: NOW
    )
    h.bot.send_message.reset_mock()
    return h
