"""Pure routing helpers for lossless (co-existing) service-bot releases.

The lossless release keeps the previous version's bot alive while a new bot
version is created.  Traffic is shifted by percentage before the previous bot
is retired.  The routing decision is persisted in the *new* publish record's
``ext["lossless_release"]`` blob so every read path (the connection resolver,
the publish-flow status endpoint and the canary control API) sees the same
state without a second database table.

This module is intentionally dependency-free: both the publish-flow service
and the device-routing service import it, so it must not import either side.

State machine (``ext["lossless_release"]["state"]``)::

    pending      -- flag written when the upgrade draft is created
    releasing    -- new version bot is being created (traffic still 100% old)
    ready        -- new version deployed + all instances exist, traffic 0%
    switching    -- traffic is being moved in stages (0 < percent < 100)
    switched     -- traffic is 100% on the new version, old still alive
    rolled_back  -- switched back to the old version, new version retired
    retired      -- old version retired, new version owns all traffic
    not_applicable -- no previous live bot existed, so normal first release ran
"""

from __future__ import annotations

import hashlib
import copy
from datetime import datetime, timezone
from typing import Any, Iterable

LOSSLESS_RELEASE_KEY = "lossless_release"

STATE_PENDING = "pending"
STATE_RELEASING = "releasing"
STATE_READY = "ready"
STATE_SWITCHING = "switching"
STATE_SWITCHED = "switched"
STATE_ROLLED_BACK = "rolled_back"
STATE_RETIRED = "retired"
STATE_NOT_APPLICABLE = "not_applicable"

#: Predecessor states a *lossless* successor may build on. ``retired`` has
#: finalised the new side and destroyed the old one; ``rolled_back`` destroyed
#: the new side and kept the old one. In both cases exactly one version is live,
#: so the successor can shift traffic from it without orphaning the other side.
#: ``ready`` / ``switching`` / ``switched`` still own a second live bot (and a
#: partial ``switching`` ratio is ambiguous), so chaining from them is refused.
TERMINAL_LOSSLESS_STATES_FOR_SUCCESSOR: frozenset[str] = frozenset(
    {STATE_RETIRED, STATE_ROLLED_BACK, STATE_NOT_APPLICABLE}
)

#: The default staged rollout.  ``advance`` walks this list in order and the
#: last entry must be 100 so the terminal stage is a full cut-over.  The Dima
#: leaves the exact ratios to the design phase; this is the implementation
#: default and callers may override it on the upgrade request.
DEFAULT_TRAFFIC_STAGES: tuple[int, ...] = (10, 50, 100)

#: Sides a caller can be pinned to while a release is mid cut-over.  The pin is
#: the *version affinity* contract: a session that has connected during a
#: ``switching`` release keeps that version when its credential expires and it
#: reconnects, instead of being re-bucketed against the newer percentage.
#: Pins are consulted only in :data:`STATE_SWITCHING`; the terminal states are
#: global answers (``switched``/``retired`` → new, ``rolled_back`` → old) so a
#: full cut-over still drains every session onto the new version.
TRAFFIC_SIDE_OLD = "old"
TRAFFIC_SIDE_NEW = "new"

#: Upper bound for the per-release affinity map stored in the publish record's
#: ``ext``.  The map is a bounded cache, not a ledger: once a release has been
#: finalized the pins are meaningless, and a busy release must not grow the
#: row without limit.  Oldest entries are evicted first.
MAX_SESSION_AFFINITY_ENTRIES = 4096


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_stages(stages: Iterable[Any] | None) -> list[int]:
    """Validate and normalise a staged-rollout list.

    ``None``/empty uses :data:`DEFAULT_TRAFFIC_STAGES`.  Values must be strictly
    increasing percentages in ``1..100``, the last must be ``100``, and there
    must be at least one intermediate stage (``< 100``) before it.  Anything else
    is rejected rather than silently coerced so a malformed request cannot
    produce a partial rollout that never reaches a full cut-over, and ``[100]``
    cannot skip the "at least one canary stage" requirement (AC3).
    """
    if stages is None:
        return list(DEFAULT_TRAFFIC_STAGES)
    normalized: list[int] = []
    for raw in stages:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"invalid lossless traffic stage: {raw!r}") from None
        if value < 1 or value > 100:
            raise ValueError(f"lossless traffic stage out of range: {value}")
        if normalized and value <= normalized[-1]:
            raise ValueError("lossless traffic stages must be strictly increasing")
        normalized.append(value)
    if not normalized:
        return list(DEFAULT_TRAFFIC_STAGES)
    if normalized[-1] != 100:
        raise ValueError("the final lossless traffic stage must be 100")
    if len(normalized) < 2:
        raise ValueError(
            "lossless traffic stages must include at least one intermediate "
            "stage before the final 100"
        )
    return normalized


def is_lossless_enabled(ext: dict[str, Any] | None) -> bool:
    state = (ext or {}).get(LOSSLESS_RELEASE_KEY)
    return bool(isinstance(state, dict) and state.get("enabled"))


def predecessor_can_seed_lossless_successor(ext: dict[str, Any] | None) -> bool:
    """Whether ``ext`` belongs to a predecessor a lossless successor may use.

    A non-lossless predecessor always has a single live version, so it is
    eligible. A lossless predecessor must have settled its canary (see
    :data:`TERMINAL_LOSSLESS_STATES_FOR_SUCCESSOR`); otherwise a successor would
    abandon or misinterpret a still-live side.
    """
    state = (ext or {}).get(LOSSLESS_RELEASE_KEY)
    if not isinstance(state, dict) or not state.get("enabled"):
        return True
    return state.get("state") in TERMINAL_LOSSLESS_STATES_FOR_SUCCESSOR


def is_partial_switch(state: dict[str, Any] | None) -> bool:
    """True when a lossless release is mid cut-over (``0 < traffic < 100``).

    A partial cut-over has no single live version: both bots serve a slice of
    traffic. Callers deriving an "old" version must fail closed rather than
    picking either side.
    """
    if not isinstance(state, dict) or not state.get("enabled"):
        return False
    if state.get("state") != STATE_SWITCHING:
        return False
    try:
        percent = int(state.get("traffic_percent") or 0)
    except (TypeError, ValueError):
        return True
    return 0 < percent < 100


def build_lossless_state(
    *,
    stages: Iterable[Any] | None,
    old_binding_id: int,
    old_bot_uuid: str,
    device_count: int,
    canary_id: str,
) -> dict[str, Any]:
    return {
        "enabled": True,
        "state": STATE_PENDING,
        "stages": normalize_stages(stages),
        "stage_index": -1,
        "traffic_percent": 0,
        "old_binding_id": int(old_binding_id),
        "old_bot_uuid": old_bot_uuid,
        "new_binding_id": None,
        "new_bot_uuid": None,
        "device_count": int(device_count),
        "canary_id": canary_id,
        #: ``{traffic_key: "old"|"new"}`` pinned on first connection while the
        #: release is switching.  Empty until the first caller is routed.
        "session_affinity": {},
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    }


def traffic_bucket(traffic_key: str, canary_id: str) -> int:
    """Stable 0..99 bucket for one caller.

    Stickiness matters for a stateful bot: a caller must not flap between the
    old and new version on every request while a stage is being observed.  The
    bucket is derived from the caller identity plus the canary id (so a new
    release does not reproduce the previous release's exact cohort).
    """
    digest = hashlib.sha1(f"{canary_id}:{traffic_key}".encode("utf-8")).hexdigest()
    return int(digest, 16) % 100


def _clamped_percent(state: dict[str, Any]) -> int:
    try:
        percent = int(state.get("traffic_percent") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, percent))


def side_for_percent(state: dict[str, Any], traffic_key: str) -> str:
    """The deterministic side for one caller at the state's current percent."""
    percent = _clamped_percent(state)
    if percent <= 0:
        return TRAFFIC_SIDE_OLD
    if percent >= 100:
        return TRAFFIC_SIDE_NEW
    canary_id = str(state.get("canary_id") or "")
    bucket = traffic_bucket(str(traffic_key), canary_id)
    return TRAFFIC_SIDE_NEW if bucket < percent else TRAFFIC_SIDE_OLD


def pinned_side(state: dict[str, Any] | None, traffic_key: str | None) -> str | None:
    """The recorded version affinity for ``traffic_key``, if any."""
    if not traffic_key or not isinstance(state, dict):
        return None
    affinity = state.get("session_affinity")
    if not isinstance(affinity, dict):
        return None
    side = affinity.get(str(traffic_key))
    if side in (TRAFFIC_SIDE_OLD, TRAFFIC_SIDE_NEW):
        return str(side)
    return None


def pin_session_affinity(
    state: dict[str, Any], traffic_key: str, *, max_entries: int = MAX_SESSION_AFFINITY_ENTRIES
) -> bool:
    """Pin ``traffic_key`` to its current side, returning whether it changed.

    Only a ``switching`` release pins.  Before the first stage the whole
    population is on the old version and after 100% it is on the new one, so a
    pin there would freeze a caller on a version the release is about to
    retire.  The map is bounded: the oldest inserted key is evicted once it
    grows past ``max_entries``.
    """
    if state.get("state") != STATE_SWITCHING:
        return False
    key = str(traffic_key)
    affinity = state.get("session_affinity")
    if not isinstance(affinity, dict):
        affinity = {}
        state["session_affinity"] = affinity
    if key in affinity:
        return False
    affinity[key] = side_for_percent(state, key)
    if len(affinity) > max_entries:
        for stale in list(affinity.keys())[: len(affinity) - max_entries]:
            affinity.pop(stale, None)
    return True


def needs_session_pin(ext: dict[str, Any] | None, traffic_key: str | None) -> bool:
    """Whether a read should persist a pin for ``traffic_key``.

    Cheap guard ahead of the CAS write: only a switching release pins, and only
    the first time a session is seen.  Every later reconnect is answered from
    the stored map without another row read.
    """
    if not traffic_key:
        return False
    state = (ext or {}).get(LOSSLESS_RELEASE_KEY)
    if not isinstance(state, dict) or not state.get("enabled"):
        return False
    if state.get("state") != STATE_SWITCHING:
        return False
    return pinned_side(state, traffic_key) is None


def select_routed_binding(
    ext: dict[str, Any] | None,
    *,
    traffic_key: str | None = None,
) -> int | None:
    """Return the binding the request should use, or ``None`` to keep the primary.

    ``traffic_key`` is the caller identity used for stable cohort selection.
    When it is ``None`` (instance listing / administrative reads) the primary
    binding (the publish record's own online binding) is returned unchanged.
    """
    state = (ext or {}).get(LOSSLESS_RELEASE_KEY)
    if not isinstance(state, dict) or not state.get("enabled"):
        return None

    old_binding_id = state.get("old_binding_id")
    new_binding_id = state.get("new_binding_id")
    lifecycle = state.get("state")

    if lifecycle == STATE_RETIRED:
        return int(new_binding_id) if new_binding_id else None
    if lifecycle in (STATE_ROLLED_BACK, STATE_NOT_APPLICABLE):
        return int(old_binding_id) if old_binding_id else None
    if not old_binding_id or not new_binding_id:
        # Still releasing, or the new binding has not been recorded yet: keep
        # serving the still-live old version.
        return int(old_binding_id) if old_binding_id else None

    try:
        percent = int(state.get("traffic_percent") or 0)
    except (TypeError, ValueError):
        percent = 0
    percent = max(0, min(100, percent))

    if percent <= 0:
        return int(old_binding_id)
    if percent >= 100:
        return int(new_binding_id)
    if traffic_key is None:
        return int(new_binding_id)

    # Version affinity: once a session has been routed during the cut-over it
    # keeps that side until the release reaches a terminal stage.  Without this
    # a reconnect re-buckets against the current percent and an established
    # session can jump versions mid-conversation.
    side = (
        pinned_side(state, str(traffic_key))
        if lifecycle == STATE_SWITCHING
        else None
    )
    if side is None:
        side = side_for_percent(state, str(traffic_key))
    if side == TRAFFIC_SIDE_NEW:
        return int(new_binding_id)
    return int(old_binding_id)


def persist_session_affinity(
    publish_repo: Any,
    publish_id: int,
    traffic_key: str | None,
    *,
    max_attempts: int = 3,
    max_entries: int = MAX_SESSION_AFFINITY_ENTRIES,
) -> bool:
    """Best-effort CAS write of the caller's version affinity.

    Routing is a read path, so the pin is written only when a connection first
    resolves during a ``switching`` release.  Concurrent writes are retried
    against the fresh row; a lost race simply means another writer already
    recorded a pin, which the next read will use.  Failures are swallowed by
    the caller (the routing answer is still correct for this request) and never
    turn a connection into an error.
    """
    if not traffic_key:
        return False
    for _attempt in range(max_attempts):
        record = publish_repo.get_by_id(publish_id)
        if record is None:
            return False
        current_ext = record.ext or {}
        if isinstance(current_ext, str):
            return False
        state = current_ext.get(LOSSLESS_RELEASE_KEY)
        if not isinstance(state, dict):
            return False
        expected_ext = copy.deepcopy(current_ext)
        updated_ext = copy.deepcopy(current_ext)
        updated_state = updated_ext.get(LOSSLESS_RELEASE_KEY)
        if not pin_session_affinity(
            updated_state, traffic_key, max_entries=max_entries
        ):
            return False
        updated_state["updated_at"] = utc_now_iso()
        if publish_repo.compare_and_set_ext(
            publish_id=publish_id,
            expected_ext=expected_ext,
            ext=updated_ext,
        ):
            return True
    return False


def public_state(ext: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a copy of the lossless state for an API response."""
    state = (ext or {}).get(LOSSLESS_RELEASE_KEY)
    if not isinstance(state, dict) or not state.get("enabled"):
        return None
    return {
        "state": state.get("state"),
        "traffic_percent": int(state.get("traffic_percent") or 0),
        "stages": list(state.get("stages") or []),
        "stage_index": int(state.get("stage_index", -1)),
        "device_count": int(state.get("device_count") or 0),
        "old_bot_uuid": state.get("old_bot_uuid"),
        "new_bot_uuid": state.get("new_bot_uuid"),
        "old_binding_id": state.get("old_binding_id"),
        "new_binding_id": state.get("new_binding_id"),
        "canary_id": state.get("canary_id"),
        "pinned_sessions": len(state.get("session_affinity") or {}),
        "created_at": state.get("created_at"),
        "updated_at": state.get("updated_at"),
        "rolled_back_at": state.get("rolled_back_at"),
        "retired_at": state.get("retired_at"),
    }
