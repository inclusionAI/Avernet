"""Explicit standard collaboration-mode domain objects."""

from ...errors import ContextCollabValidationError as Invalid
from .hand_off import CollabModeHandOff
from .open_discuss import CollabModeOpen
from .react import CollabModeReact
from .workflow import CollabModeWorkflow

ALL_MODES = (
    CollabModeWorkflow(),
    CollabModeReact(),
    CollabModeHandOff(),
    CollabModeOpen(),
)
ALL_MODES_BY_NAME = {mode.name: mode for mode in ALL_MODES}


def standard_mode(value: str):
    if type(value) is not str or value not in ALL_MODES_BY_NAME:
        raise Invalid("invalid standard collaboration mode")
    return ALL_MODES_BY_NAME[value]


def mode_selection(value: dict) -> dict:
    mode = standard_mode(value["mode"])
    return {
        "kind": "standard_mode",
        "mode": mode.name,
        "parameters": value["parameters"],
    }


__all__ = [
    "ALL_MODES",
    "ALL_MODES_BY_NAME",
    "CollabModeHandOff",
    "CollabModeOpen",
    "CollabModeReact",
    "CollabModeWorkflow",
    "mode_selection",
    "standard_mode",
]
