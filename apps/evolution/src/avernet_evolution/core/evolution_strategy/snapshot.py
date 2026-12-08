"""Wire identity shared by the registration tool and the isolated Worker (stdlib only)."""

import hashlib
import json

LIMIT = 128 * 1024
PREFIXES = ("dev/", "sim-dev/")  # retain existing immutable development refs
COMMAND = "python -m avernet_evolution.plugins.strategy_worker"


def canonical(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def snapshot_ref(snapshot):
    digest = hashlib.sha256(canonical(snapshot)).hexdigest()
    return f"{snapshot['manifest']['id']}@0.0.0-dev.h{digest}"
