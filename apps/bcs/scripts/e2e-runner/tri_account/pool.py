"""Batch-scoped pool of C-owned temporary Bots for the fresh-pair kits.

The pool is intentionally batch scoped: every entry is created by this process
through the reviewed provisioning sequence (create -> authorize -> auth-status
-> issued -> engine running -> protected baseline) and is always retired by
``close`` with a verified 404. Cross-run reuse is out of scope until the
reviewed profile contract (``created_per_run``, ``max_lifetime_seconds`` and
the pre-run sweep) is revised.

The engine owns only lifecycle order and fail-closed invariants. Every remote
call is a ``tri_account_preprod_run.Runner`` method already reviewed
elsewhere in this package; this module performs no I/O of its own and never
persists a Cookie, Bot token, approval URL or account value into an entry,
the evidence dict, or a Blocked reason.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from tri_account_preprod_run import GroupExitForbiddenError, GroupRoleTransferError

from .bindings import Blocked, require
from .preflight import friend_connections_view

MIN_LIVE_READY = 1
MAX_LIVE_ENTRIES = 4

PROVISIONING = "provisioning"
READY = "ready"
CHECKED_OUT = "checked_out"
RETIRED = "retired"
FAILED = "failed"

# Constant, non-sensitive failure classifications only.
REASON_CREATION = "fresh_creation_unconfirmed"
REASON_IDENTITY = "fresh_identity_unconfirmed"
REASON_SETUP = "fresh_setup_failed"
REASON_CLEANUP = "fresh_cleanup_unconfirmed"
REASON_BASELINE = "fresh_bot_baseline"
REASON_PENDING_BASELINE = "fresh_pending_baseline"
REASON_RESET = "temp_reset_unconfirmed"
REASON_GROUP_SCOPE = "temp_bot_group_scope_unverified"
REASON_GROUP_EXIT = "temp_bot_group_exit_unconfirmed"
REASON_GROUP_ROLE_TRANSFER = "temp_bot_group_role_transfer"
REASON_GROUP_FORBIDDEN = "temp_bot_group_exit_forbidden"
REASON_ORDER = "temp_bot_pool_order"
REASON_CAPACITY = "temp_bot_pool_capacity"
REASON_EXHAUSTED = "fresh_pool_exhausted"
REASON_LEASE_ACTIVE = "fresh_lease_active"

_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
_REQUEST_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
_MEMBERSHIPS = ("direct", "session_only")


class _ScopeUnverified(Exception):
    """Internal: membership enumeration was not provably bounded."""


def member_of(owner: dict, actor: dict) -> dict:
    """Owner-cookie member view for friend reads, exactly as the lease used."""
    return {"bot": actor, "account": owner, "account_key": owner.get("key", actor.get("account", "C"))}


def page_rows(payload: dict) -> list[dict]:
    """Normalize one reviewed friend page; drift blocks instead of guessing."""
    view = friend_connections_view(payload)
    require(view is not None and view["total"] == len(view["items"]), REASON_BASELINE)
    return view["items"]


def verify_baseline(runner, owner: dict, actor: dict, *, initial: bool = False) -> None:
    """Pristine-pair baseline: protected visibility, zero connections, zero pending."""
    member = member_of(owner, actor)
    try:
        bot_id = actor["bot_id"].split(":")[0]
        if initial:
            runner.ensure_temp_protected(owner, bot_id)
        else:
            runner.ensure_temp_protected(owner, bot_id, check_only=True)
        require(not page_rows(runner.list_connections(member)), REASON_BASELINE)
        require(not page_rows(runner.list_pending(member)), REASON_PENDING_BASELINE)
    except Blocked:
        raise
    except Exception:
        raise Blocked(REASON_BASELINE) from None


def _bot_id(value: object, *, exclude: str | None = None) -> str | None:
    if not isinstance(value, dict) or value.get("type") != "bot":
        return None
    actor_id = value.get("id")
    if not isinstance(actor_id, str) or not _ID_PATTERN.fullmatch(actor_id):
        return None
    if exclude is not None and actor_id == exclude:
        return None
    return actor_id


def reset_temp_bot(runner, owner: dict, actor: dict, *, max_passes: int = 2) -> None:
    """Restore one pooled entry to the pristine baseline before the next checkout.

    Order is fixed: pending decisions (cancel when the temp Bot is requester,
    reject when it is the target) -> edge revocation from the temp vantage ->
    owner-identity protected visibility -> full baseline re-verify. Every step
    is read-back confirmed; any drift or unknown row fails closed and the entry
    is never reused.
    """
    actor_id = actor["bot_id"]
    bot_id = actor_id.split(":")[0]
    member = member_of(owner, actor)

    passes = 0
    while True:
        rows = [row for row in page_rows(runner.list_pending(member))
                if row.get("status") == "pending"]
        if not rows:
            break
        if passes >= max_passes:
            raise Blocked(REASON_RESET)
        handled = set()
        for row in rows:
            request_id = row.get("request_id")
            from_actor = row.get("from_actor")
            to_actor = row.get("to_actor")
            require(isinstance(request_id, str)
                    and _REQUEST_PATTERN.fullmatch(request_id) is not None
                    and request_id not in handled, REASON_RESET)
            handled.add(request_id)
            if _bot_id(from_actor) == actor_id:
                runner.decide_friend_request(member, request_id, "cancel")
            elif _bot_id(to_actor) == actor_id:
                runner.decide_friend_request(member, request_id, "reject")
            else:
                raise Blocked(REASON_RESET)
        passes += 1

    peers = ["never"]
    while peers:
        peers = []
        for row in page_rows(runner.list_connections(member)):
            peer_id = _bot_id(row.get("actor"), exclude=actor_id)
            if peer_id is None:
                raise Blocked(REASON_RESET)
            peers.append(peer_id)
        if not peers:
            break
        require(len(set(peers)) == len(peers), REASON_RESET)
        for peer_id in peers:
            runner.revoke_friendship(member, member_of(owner, {"bot_id": peer_id}))

    runner.ensure_temp_protected(owner, bot_id)
    verify_baseline(runner, owner, actor, initial=True)


def _collect_group_ids(runner, owner: dict, actor_id: str) -> list[str]:
    group_ids: list[str] = []
    for membership in _MEMBERSHIPS:
        rows = runner.list_bot_groups(owner, actor_id, membership=membership)
        if not isinstance(rows, list) or len(rows) > 100:
            raise _ScopeUnverified(membership)
        for group_id in rows:
            if (not isinstance(group_id, str) or not group_id
                    or len(group_id) > 128 or not group_id.isascii()):
                raise _ScopeUnverified(membership)
            if group_id not in group_ids:
                group_ids.append(group_id)
    return group_ids


def exit_bot_groups(runner, owner: dict, actor_id: str) -> None:
    """Leave only as this lease. A management role is not proof we created a group."""
    try:
        group_ids = _collect_group_ids(runner, owner, actor_id)
        for group_id in group_ids:
            detail = runner.read_group(owner, group_id)
            if detail is None:
                continue
            require(detail.get("group_id") == group_id, REASON_GROUP_SCOPE)
            if any(isinstance(row, dict) and row.get("actor_id") == actor_id
                   for row in detail["participants"]):
                runner.leave_group(owner, group_id, actor_id)
        require(not _collect_group_ids(runner, owner, actor_id), REASON_GROUP_EXIT)
    except Blocked:
        raise
    except _ScopeUnverified:
        raise Blocked(REASON_GROUP_SCOPE) from None
    except GroupRoleTransferError:
        raise Blocked(REASON_GROUP_ROLE_TRANSFER) from None
    except GroupExitForbiddenError:
        raise Blocked(REASON_GROUP_FORBIDDEN) from None
    except Exception:
        # Never let a transport error skip terminal deletion of this or later slots.
        raise Blocked(REASON_GROUP_EXIT) from None


def dispose_temp_bot(runner, owner: dict, bot_id: str, *, evidence: dict | None = None) -> None:
    """Retire one Bot: exit groups, delete it, verify exact absence.

    Group exit is best effort but never silent; a confirmed leftover blocks
    disposal with its own constant reason. The terminal Bot delete is always
    attempted, because removing the Bot is the strongest cleanup the pool may
    perform, and the reviewed owner read-back proves the 404.
    """
    scope_reason = None
    try:
        exit_bot_groups(runner, owner, bot_id + ":" + owner["user_id"])
    except Blocked as exc:
        scope_reason = str(exc)
    delete_failed = False
    try:
        runner.delete_temp_bot(owner, bot_id)
    except Exception:
        delete_failed = True
    if evidence is not None:
        evidence["temp_cleanup"] = "unconfirmed" if (scope_reason or delete_failed) else "deleted"
    if delete_failed:
        raise Blocked(REASON_CLEANUP)
    if scope_reason is not None:
        raise Blocked(scope_reason)


@dataclass
class PoolEntry:
    bot_id: str
    actor: dict
    state: str


class TempBotPool:
    """Single-owner lifecycle engine; ordering and cleanup rules are enforced here."""

    def __init__(self, runner, owner: dict, *, evidence: dict | None = None,
                 capacity: int = 1, authorize: bool = False,
                 approve=None, fixed_ids=frozenset()) -> None:
        require(isinstance(capacity, int) and MIN_LIVE_READY <= capacity <= MAX_LIVE_ENTRIES,
                REASON_CAPACITY)
        require(owner.get("key") == "C", "isolation")
        self._runner = runner
        self._owner = owner
        self._evidence = evidence
        self._capacity = capacity
        self._authorize = authorize
        self._approve = approve
        self._fixed_ids = frozenset(fixed_ids)
        self._entries: list[PoolEntry] = []
        self._writer_seen = False
        self._closed = False

    def __enter__(self) -> PoolEntry:
        return self.acquire()

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    @property
    def entries(self) -> tuple[PoolEntry, ...]:
        return tuple(self._entries)

    def _provision(self) -> PoolEntry:
        try:
            bot_id, link, body = self._runner.create_temp_bot(self._owner)
        except Exception:
            raise Blocked(REASON_CREATION) from None
        # Only a bare ID from this create response, absent from the local
        # inventory, may enter the pool; the check happens before the entry is
        # registerable, so an ambiguous ID is never disposed.
        require(isinstance(bot_id, str) and _ID_PATTERN.fullmatch(bot_id) is not None
                and bot_id not in self._fixed_ids, REASON_IDENTITY)
        entry = PoolEntry(bot_id=bot_id, state=PROVISIONING,
                          actor={"bot_id": bot_id + ":" + self._owner["user_id"],
                                 "account": "C"})
        self._entries.append(entry)
        try:
            if self._authorize:
                self._runner.authorize_temp_bot(self._owner, bot_id, link)
            else:
                require(link and self._approve(link) is True, "approval_required")
            self._runner.post_temp_bot_auth_status(self._owner, bot_id, body)
            self._runner.wait_temp_bot_issued(self._owner, bot_id)
            self._runner.wait_temp_bot_engine(self._owner, bot_id)
            verify_baseline(self._runner, self._owner, entry.actor, initial=True)
        except Blocked:
            dispose_temp_bot(self._runner, self._owner, bot_id, evidence=self._evidence)
            raise
        except Exception:
            dispose_temp_bot(self._runner, self._owner, bot_id, evidence=self._evidence)
            raise Blocked(REASON_SETUP) from None
        entry.state = READY
        return entry

    def _checkout(self, entry: PoolEntry, *, writer: bool) -> PoolEntry:
        require(entry.state == READY, REASON_ORDER)
        if writer:
            require(not self._writer_seen, REASON_ORDER)
            self._writer_seen = True
        else:
            require(not self._writer_seen, REASON_ORDER)
        entry.state = CHECKED_OUT
        return entry

    def acquire(self) -> PoolEntry:
        """Return the single ready entry, provisioning one when the pool is empty."""
        ready = [entry for entry in self._entries if entry.state == READY]
        if ready:
            return self._checkout(ready[0], writer=False)
        live = [entry for entry in self._entries if entry.state != RETIRED]
        require(len(live) < self._capacity, REASON_CAPACITY)
        return self._checkout(self._provision(), writer=False)

    def checkout(self, *, writer: bool = False) -> PoolEntry:
        """Batch engine: writers are last and single-use; readers precede them."""
        self._require_open()
        ready = [entry for entry in self._entries if entry.state == READY]
        require(ready, REASON_ORDER)
        return self._checkout(ready[0], writer=writer)

    def release(self, entry: PoolEntry, *, writer: bool = False) -> None:
        """Readers release verify-only; writers release through a full reset."""
        self._require_open()
        require(entry.state == CHECKED_OUT, REASON_ORDER)
        if writer:
            reset_temp_bot(self._runner, self._owner, entry.actor)
        else:
            verify_baseline(self._runner, self._owner, entry.actor)
        entry.state = READY

    def retire(self, entry: PoolEntry) -> None:
        """Dispose one entry now: exit groups, delete the Bot, verify absence."""
        self._require_open()
        require(entry.state != RETIRED, REASON_ORDER)
        dispose_temp_bot(self._runner, self._owner, entry.bot_id, evidence=self._evidence)
        entry.state = RETIRED

    def _require_open(self) -> None:
        require(not self._closed, REASON_ORDER)

    def close(self) -> None:
        """Unified cleanup on every exit path: each entry, in reverse acquisition.

        One entry's failure never skips another entry's disposal. A delete
        failure is fatal once every entry was attempted; a group-exit failure
        reports its own constant reason but never blocks the terminal Bot
        delete, and no entry is ever silently retained.
        """
        if self._closed:
            return
        self._closed = True
        first_reason: str | None = None
        delete_failed = False
        for entry in reversed(self._entries):
            if entry.state == RETIRED:
                continue
            try:
                exit_bot_groups(self._runner, self._owner, entry.actor["bot_id"])
            except Blocked as exc:
                entry.state = FAILED
                if first_reason is None:
                    first_reason = str(exc)
            try:
                self._runner.delete_temp_bot(self._owner, entry.bot_id)
                if entry.state != FAILED:
                    entry.state = RETIRED
            except Exception:
                entry.state = FAILED
                delete_failed = True
                if first_reason is None:
                    first_reason = REASON_CLEANUP
        if self._evidence is not None:
            self._evidence["temp_cleanup"] = "unconfirmed" if (
                first_reason is not None or delete_failed) else "deleted"
        if delete_failed:
            raise Blocked(REASON_CLEANUP)
        if first_reason is not None:
            raise Blocked(first_reason)
