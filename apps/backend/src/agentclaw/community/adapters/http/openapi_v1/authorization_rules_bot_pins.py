"""Authorization rows for the user-level Bot pin preference contract."""

from __future__ import annotations

from .models_authorization import NoCheck

# Bot pins are the caller's own display preference, not an authority over the
# named Bot: the row is keyed to the verified user and a Bot grant would add
# nothing. Managed-list writes additionally require ownership at the handler;
# app-only callers are REFUSED (admission.py).
BOT_PIN_AUTHORIZATION = {
    ("GET", "/openapi/v1/bots/pins"): NoCheck(
        "the caller's own persisted Bot pin list; app-only callers are REFUSED (admission.py)"
    ),
    ("PUT", "/openapi/v1/bots/pins/{bot_id}"): NoCheck(
        "the caller's own Bot pin preference; app-only callers are REFUSED and the managed list checks ownership"
    ),
}
