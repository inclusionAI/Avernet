"""Admission rows for the user-level Bot pin preference contract."""

from __future__ import annotations

from .admission_modes import AdmissionMode

# A signed human only, and no Bot grant: the row is a display preference,
# never an authority over the Bot.
BOT_PIN_ADMISSION: dict[tuple[str, str], AdmissionMode] = {
    ("GET", "/openapi/v1/bots/pins"): AdmissionMode.REFUSED,
    ("PUT", "/openapi/v1/bots/pins/{bot_id}"): AdmissionMode.REFUSED,
}
