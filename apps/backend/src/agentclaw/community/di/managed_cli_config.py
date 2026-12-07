"""Deployment visibility for market CLI entry points."""

from pydantic import BaseModel, ConfigDict, Field


class ManagedCliConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool = True
    user_whitelist: list[str] = Field(default_factory=list)

    def is_managed_cli_visible(self, user_id: str | None) -> bool:
        return self.enabled or (bool(user_id) and user_id in self.user_whitelist)
