"""Write multiplayer word entries through the referee's authenticated BCS CLI."""

import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4


class PrivateDealError(RuntimeError):
    """A word entry was not confirmed by BCS."""


def publish_private_words(
    session_id: str,
    referee_id: str,
    human_seats: list[dict[str, Any]],
    cli: Callable[..., tuple[int, str, str]],
    last_json: Callable[[str], dict[str, Any] | None],
) -> dict[str, str]:
    refs = {seat["actor_id"]: f"undercover-word-{uuid4().hex}" for seat in human_seats}

    def write(operation: str, ref: str, visible_to: str, *args: str) -> None:
        code, stdout, _ = cli(
            "group-context", operation, "--session-id", session_id,
            "--scope-level", "session", "--name", ref,
            "--visible-to", json.dumps({"userIds": [visible_to]}), *args,
        )
        if code or (last_json(stdout) or {}).get("status") != "ok":
            raise PrivateDealError("Could not confirm a private word write.")

    for seat in human_seats:
        write("add", refs[seat["actor_id"]], referee_id, "--content", seat["word"])
    for actor_id, ref in refs.items():
        write("update", ref, actor_id, "--change-reason", "Grant the dealt word to its seat")
    return refs
