from unittest.mock import MagicMock

from secbaas.community.api.bcn import BcnDownlinkService as BcnDownlinkServiceProtocol
from secbaas.community.api.bot_interaction import BotInteractionService
from secbaas.community.api.bot_runtime import BotRunAbortService
from secbaas.community.core.repository.api_gateway import APIKeyRepository
from secbaas.community.core.repository.bot_run import BotRunRepository
from secbaas.community.core.service.bcn import DefaultBcnDownlinkService
from secbaas.community.core.service.bcn.uplink import BcnUplinkClient
from secbaas.community.core.service.bot_run import (
    BotRunner,
)

# Assign value, will trigger mypy type check
_bcn_downlink_service: BcnDownlinkServiceProtocol = DefaultBcnDownlinkService(
    bot_runner=MagicMock(spec=BotRunner),
    api_key_repository=MagicMock(spec=APIKeyRepository),
    bcn_api_key_prefix="test-prefix",
    uplink_client=MagicMock(spec=BcnUplinkClient),
    run_repository=MagicMock(spec=BotRunRepository),
    interaction_service=MagicMock(spec=BotInteractionService),
    abort_service=MagicMock(spec=BotRunAbortService),
)
