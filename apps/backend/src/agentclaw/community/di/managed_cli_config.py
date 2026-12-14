"""Deployment visibility for the Market CLI frontend."""

from pydantic import BaseModel, ConfigDict


class ManagedCliConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool = True
