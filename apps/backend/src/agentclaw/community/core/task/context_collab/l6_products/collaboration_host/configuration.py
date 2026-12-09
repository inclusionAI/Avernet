"""Validated deployment-only Host settings; no endpoints in DSL or task text."""

from dataclasses import dataclass
from urllib.parse import urlsplit
from ...errors import ContextCollabValidationError as Invalid


@dataclass(frozen=True)
class HostSettings:
    command_base_url: str
    planner_bots: tuple[str, ...]
    reviewer_bots: tuple[str, ...]
    group_sender_bot: str

    @classmethod
    def parse(cls, value):
        if type(value) is not dict or set(value) != {
            "command_base_url",
            "planner_bots",
            "reviewer_bots",
            "group_sender_bot",
        }:
            raise Invalid(
                "DSL host requires command_base_url, planner_bots, reviewer_bots, group_sender_bot"
            )
        url = value["command_base_url"]
        if type(url) is not str:
            raise Invalid("invalid DSL task bridge URL")
        try:
            parts = urlsplit(url)
            valid = (
                parts.scheme in {"http", "https"}
                and parts.hostname
                and not parts.username
                and not parts.password
                and not parts.query
                and not parts.fragment
                and len(url) <= 2048
            )
        except ValueError:
            valid = False
        if not valid:
            raise Invalid("invalid DSL task bridge URL")
        for key in ("planner_bots", "reviewer_bots"):
            values = value[key]
            if (
                type(values) is not list
                or not 1 <= len(values) <= 100
                or any(
                    type(v) is not str or not v.strip() or len(v) > 256 for v in values
                )
                or len(set(values)) != len(values)
            ):
                raise Invalid(
                    "DSL host Bot pools must be bounded nonempty unique lists"
                )
        sender = value["group_sender_bot"]
        if type(sender) is not str or not sender.strip() or len(sender) > 256:
            raise Invalid("DSL group sender Bot is required")
        return cls(
            url.rstrip("/"),
            tuple(value["planner_bots"]),
            tuple(value["reviewer_bots"]),
            sender,
        )
