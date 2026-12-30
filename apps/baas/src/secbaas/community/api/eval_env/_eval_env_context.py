"""Evaluation routing data, independent of HTTP and the observation root ID."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class EvalEnvContext:
    """A zone or legacy tag, optionally pinned to one standard lifecycle."""

    default_tag: str | None = None
    env_id: str | None = None

    @property
    def effective_tag(self) -> str | None:
        if self.default_tag is None and self.env_id is not None:
            return "eval"
        return self.default_tag

    @classmethod
    def from_run_metadata(
        cls, metadata: dict[str, Any] | None, *, stage: str | None = None
    ) -> "EvalEnvContext | None":
        """Only standard evaluation runs have a zone and a lifecycle selector."""
        if not isinstance(metadata, dict) or metadata.get("biz_scene") == "rsi_eval":
            return None
        if stage is None:
            options = metadata.get("bot_options")
            stage = (
                options.get("lifecycle_stage") if isinstance(options, dict) else None
            )
        tag = metadata.get("default_tag") or "eval"
        if stage != "eval" or tag not in ("default", "eval"):
            return None
        return cls(default_tag=tag, env_id=metadata.get("eval_env_id"))

    def to_metadata(
        self, *, bot_options: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        tag = self.effective_tag
        if tag is None:
            return {}
        if self.env_id is not None and tag not in ("default", "eval"):
            raise ValueError("Invalid evaluation zone")
        return {
            "bot_options": {**(bot_options or {}), "lifecycle_stage": "eval"},
            "default_tag": tag,
            **({"eval_env_id": self.env_id} if self.env_id is not None else {}),
        }
