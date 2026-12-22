"""One owner-authorized, in-memory credential exchange for the current C lease."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess

from bcs_e2e.profile import unique_keys
from .bindings import Blocked, require


def _check_helper(path: Path) -> None:
    reason = 'fresh_bot_issuer_invalid'
    try:
        info = path.lstat()
        parent = path.parent.stat()
        require(path.is_absolute() and path.resolve(strict=True) == path
                and stat.S_ISREG(info.st_mode) and os.access(path, os.X_OK)
                and info.st_uid == parent.st_uid == os.geteuid()
                and not (info.st_mode & 0o077 or parent.st_mode & 0o077), reason)
    except (OSError, RuntimeError):
        raise Blocked(reason) from None


def owner_issuer(path: Path, environment: str):
    # Validate before provisioning and again after the potentially long approval.
    _check_helper(path)

    def issue(*, owner_id: str, bot_id: str) -> dict:
        _check_helper(path)
        request = dict(owner_id=owner_id, bot_id=bot_id, environment=environment)
        # The helper authenticates independently. Do not pass account secrets,
        # inherited shell overrides, profile contents or the approval URL.
        result = subprocess.run([str(path)], cwd=path.parent, timeout=30, check=True,
                                input=(json.dumps(request) + '\n').encode(),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={'HOME': str(Path.home()), 'PATH': os.defpath})
        if len(result.stdout) > 16384:
            return {}
        reply = json.loads(result.stdout, object_pairs_hook=unique_keys)
        if not isinstance(reply, dict) or any(reply.get(k) != v for k, v in request.items()):
            return {}
        if set(reply) != {*request, 'session_token'}:
            return {}
        # with_issued_member performs the token and fixed-credential checks.
        return dict(owner_id=owner_id, bot_id=bot_id, token=reply['session_token'])

    return issue
