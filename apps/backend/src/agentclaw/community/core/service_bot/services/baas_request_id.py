"""BaaS request correlation shared by Bot creation and publish operations."""

import hashlib
import re


def to_baas_request_id(readable: str) -> str:
    """Fold a readable correlation string into BaaS's request-id contract.

    BaaS accepts only 32–64 ASCII letters, digits, hyphens and underscores.
    Invalid characters become underscores; short values receive a deterministic
    MD5 suffix, and long values are capped at 64 characters. The conversion is
    stable, so the same lifecycle produces the same correlation ID on retries.
    """
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", readable)
    if len(safe) < 32:
        safe = f"{safe}_{hashlib.md5(readable.encode()).hexdigest()}"
    return safe[:64]
