"""Environment-wide admission for collaboration scheduling, never task ownership."""

import json

from sqlalchemy.orm import Session

from agentclaw.community.log import get_logger
from agentclaw.community.utils.app_utils import get_current_executor_app
from agentclaw.community.utils.env_utils import get_current_env
from .orm import TaskConfigModel
from .repository_protocol import TaskConfigRepositoryProtocol

logger = get_logger()
CONFIG_NAME = "context_collab_scheduler_owner"
_DEFAULT = "agentclaw"
_ENGINE = "agentclawengine"


class CollaborationSchedulerOwner:
    def __init__(self, repository: TaskConfigRepositoryProtocol | None):
        self.repository = repository

    def allowed(self, session: Session | None = None) -> bool:
        """Read fresh at tick/lookup time and again inside each short claim."""
        # A failed deployment identity is not a failed configuration read:
        # never let an unidentified process impersonate the default application.
        try:
            app = get_current_executor_app()
        except ValueError:
            logger.warning("CONTEXT_COLLAB_ERROR, scheduler.invalid_application")
            return False
        env = get_current_env()
        owner = self._pre_owner(session) if env == "pre" else _DEFAULT
        return app == owner

    def _pre_owner(self, session: Session | None) -> str:
        try:
            if session is None:
                if self.repository is None:
                    raise RuntimeError("scheduler configuration repository unavailable")
                row = self.repository.get_by_name(env="pre", config_name=CONFIG_NAME)
            else:
                # Use a current read in the reservation transaction even if the
                # earlier scan fell back. SQLite already holds BEGIN IMMEDIATE.
                row = (
                    session.query(
                        TaskConfigModel.config_type, TaskConfigModel.config_value
                    )
                    .filter_by(env="pre", config_name=CONFIG_NAME)
                    .with_for_update()
                    .one_or_none()
                )
            if row is None:
                return _DEFAULT
            if row.config_type != "single_string":
                raise ValueError("invalid scheduler owner type")
            value = json.loads(row.config_value)
            if value in (_DEFAULT, _ENGINE):
                return value
            raise ValueError("invalid scheduler owner value")
        except Exception as exc:
            # Never log raw config, SQL or connection details.
            logger.warning(
                "CONTEXT_COLLAB_ERROR, scheduler.owner_fallback env=pre owner=%s "
                "phase=%s error_type=%s",
                _DEFAULT,
                "claim" if session is not None else "lookup",
                type(exc).__name__,
            )
            return _DEFAULT
