"""Deployment visibility for market CLI entry points."""

from pydantic import BaseModel, ConfigDict


class ManagedCliConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool = True
