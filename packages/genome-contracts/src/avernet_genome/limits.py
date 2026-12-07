"""Wire bounds matching Backend Content Store; importing Backend is not required."""

from __future__ import annotations

import re

#: Wire address of a blob, including strict start and end anchors.
DIGEST_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")

#: A Provenance actor must fit the Backend audit columns at write time.
MAX_AUDIT_ACTOR_CHARS = 1100

__all__ = ["DIGEST_RE", "MAX_AUDIT_ACTOR_CHARS"]
