"""Validated deployment-only Host settings; no endpoints in DSL or task text."""

from dataclasses import dataclass

from ...errors import ContextCollabValidationError as Invalid


@dataclass(frozen=True)
class HostSettings:
    planner_bots: tuple[str, ...]
    group_sender_bot: str

    @classmethod
    def parse(cls, value):
        if type(value) is not dict or set(value) != {
            "planner_bots",
            "group_sender_bot",
        }:
            raise Invalid("DSL host requires planner_bots, group_sender_bot")
        for key in ("planner_bots",):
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
            tuple(value["planner_bots"]),
            sender,
        )
