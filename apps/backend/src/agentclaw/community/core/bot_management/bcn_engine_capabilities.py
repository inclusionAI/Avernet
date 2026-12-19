"""Engine-derived capability flags projected to BCN.

The single owner of "which engines advertise which BCN capability". Callers
pass the Bot's ``active_engine`` and send the result; they never compare
engine names themselves. Stdlib-only so the repository layer can project the
same value without importing the engine provisioning registry.
"""

from __future__ import annotations

#: Engines whose runtime supports A2A. Everything else, including a missing
#: engine, is reported as unsupported.
A2A_SUPPORTED_ENGINE_TYPES: frozenset[str] = frozenset({"openclaw"})


def resolve_bcn_a2a_supported(active_engine: str | None) -> bool:
    """Return the ``a2a_supported`` value BCN receives for ``active_engine``."""
    if not isinstance(active_engine, str):
        return False
    return active_engine.strip().lower() in A2A_SUPPORTED_ENGINE_TYPES
