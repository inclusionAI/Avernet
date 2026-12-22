"""One temporary C fixture per explicitly authorized, ordered batch.

``TempBotPool`` is the batch-scoped pool behind the fresh-pair kits: it
eagerly provisions its declared size before any kit runs, leases entries one
individually or as an exclusive team, taints an entry whose scoped body fails, and
retires every entry in reverse order with a verified owner-side 404 on every
exit path. ``fresh_lease`` is the single-entry specialization used by the
lower-level integration surface.
"""
from contextlib import contextmanager
from pathlib import Path
import re

from tri_account_preprod_run import Runner
from .bindings import Blocked, read_json, require
from .pool import (REASON_BASELINE, REASON_CLEANUP, REASON_CREATION, REASON_EXHAUSTED,
                   REASON_GROUP_EXIT, REASON_IDENTITY, REASON_LEASE_ACTIVE, REASON_SETUP,
                   dispose_temp_bot, exit_bot_groups, member_of as _member, page_rows as _items,
                   verify_baseline)

REASONS = (REASON_CREATION, REASON_IDENTITY, REASON_SETUP, REASON_CLEANUP, REASON_BASELINE)

READY = "ready"
ACTIVE = "active"
TAINTED = "tainted"
RETIRED = "retired"

SETUP_STAGE = {
    'browser', 'authorize', 'auth_status', 'issued', 'engine', 'baseline',
}
_AUTHORIZE_LABELS = (
    ("executable doesn't exist", 'browser_missing'),
    ("no module named 'playwright'", 'playwright_unavailable'),
    ('timeout', 'authorize_timeout'),
    ('playwright is not available', 'playwright_unavailable'),
    ('untrusted approval origin', 'authorize_untrusted_origin'),
    ('authorize button not found', 'authorize_button_not_found'),
    ('create response has no redirect_url/iframe_url', 'authorize_missing_link'),
)


class PoolLease:
    """One checkout of one pooled temporary Bot."""

    def __init__(self, pool, entry):
        self._pool = pool
        self._entry = entry
        self._entered = False

    @property
    def bot_id(self) -> str:
        return self._entry.bot_id

    @property
    def runner(self):
        return self._pool._runner

    @property
    def scoped(self) -> dict:
        return {**self._pool._actors, 'c_temp': self._entry.actor}

    def __enter__(self) -> "PoolLease":
        require(not self._entered, REASON_EXHAUSTED)
        self._pool._activate(self._entry)
        self._entered = True
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._pool._release(self._entry, failed=exc_type is not None)
        return False

    def __iter__(self):
        yield self._pool._runner
        yield self.scoped


class TempBotPool:
    """Eagerly provisioned, sequentially leased, uniformly retired Bot pool."""

    def __init__(self, profile, accounts, actors, root, approve=None, *,
                 authorize=False, evidence=None, size=1, extra_slots=0):
        require(not (authorize and approve is not None), 'confirmation')
        require(authorize or callable(approve), 'fresh_bot_required')
        require(profile['scenarios']['temp_bot_friend_add_remove']['owner'] == 'C', 'isolation')
        require(isinstance(size, int) and 1 <= size <= 4, 'fresh_pool_size')
        self._evidence = evidence
        self._owner = accounts['C']
        self._actors = dict(actors)
        self._runner = Runner(profile, accounts, allow_write=True, authorize_temp_bot=authorize,
                              evidence_dir=root, timeout=20)
        self._authorize = authorize
        self._approve = approve
        require(type(extra_slots) is int and 0 <= extra_slots <= 4 - size, 'fresh_pool_size')
        self._size = size
        self._slots = size + extra_slots
        self._fixed = {actor['bot_id'].split(':')[0] for actor in actors.values()}
        for row in read_json(Path(self._owner['account_dir']).expanduser() / 'bots.json')['bots']:
            if row.get('bcn_bot_id'):
                self._fixed.add(row['bcn_bot_id'].split(':')[0])
        self._entries = []
        self._active = None
        self._closed = False
        self._creating = False

    def __enter__(self) -> "TempBotPool":
        require(not self._closed and not self._entries, REASON_EXHAUSTED)
        try:
            self._fixed.update(self._runner.live_temp_exclusions(self._owner, self._slots))
            if self._authorize:
                try:
                    self._runner.check_temp_browser()
                except Exception as error:
                    self._mark_setup_stage('browser', self._authorization_detail(error))
                    raise Blocked('fresh_browser_unavailable') from None
            self._provision_batch()
        except BaseException:
            # __exit__ does not run when approval or setup is interrupted.
            self._dispose_created()
            raise
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    @property
    def entries(self) -> tuple:
        return tuple(self._entries)

    def _provision_batch(self) -> None:
        """Create every slot first; only then authorize and verify each entry."""
        seen = set()
        for _ in range(self._size):
            try:
                self._creating = True
                bot_id, link, body = self._runner.create_temp_bot(self._owner)
            except Exception:
                raise Blocked(REASON_CREATION) from None
            # Only a bare ID from this create response, absent from the local
            # inventory and from this batch, may enter the pool.
            if (not isinstance(bot_id, str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', bot_id) is None
                    or bot_id in self._fixed or bot_id in seen):
                raise Blocked(REASON_IDENTITY)
            seen.add(bot_id)
            self._entries.append(_Entry(bot_id, link, body))
            self._creating = False
        for entry in self._entries:
            try:
                self._setup(entry)
            except Blocked:
                raise
            except Exception:
                raise Blocked(REASON_SETUP) from None

    def _mark_setup_stage(self, stage: str, detail: str | None = None) -> None:
        """Attach only a closed set of stage labels; never attach URLs or errors."""
        require(stage in SETUP_STAGE, 'fresh_setup_stage')
        if self._evidence is not None:
            self._evidence['setup_stage'] = stage
            if detail is not None:
                self._evidence['setup_detail'] = detail

    @staticmethod
    def _authorization_detail(error):
        text = str(error).lower()
        return next((label for needle, label in _AUTHORIZE_LABELS if needle in text),
                    'authorize_unverified')

    def _setup(self, entry) -> None:
        stage = 'authorize'
        try:
            if self._authorize:
                self._runner.authorize_temp_bot(self._owner, entry.bot_id, entry.link)
            else:
                require(entry.link and self._approve(entry.link) is True, 'approval_required')
            stage = 'auth_status'
            self._runner.post_temp_bot_auth_status(self._owner, entry.bot_id, entry.body)
            stage = 'issued'
            self._runner.wait_temp_bot_issued(self._owner, entry.bot_id)
            stage = 'engine'
            self._runner.wait_temp_bot_engine(self._owner, entry.bot_id)
            stage = 'baseline'
            entry.actor = {"bot_id": entry.bot_id + ":" + self._owner["user_id"], "account": "C"}
            verify_baseline(self._runner, self._owner, entry.actor, initial=True)
        except Exception as error:
            detail = self._authorization_detail(error) if stage == 'authorize' else None
            if stage == 'engine' and str(error) in (
                    'engine_not_ready_409', 'engine_unreachable', 'engine_auth_failed',
                    'engine_not_running', 'engine_unavailable'):
                detail = str(error)
            self._mark_setup_stage(stage, detail)
            raise
        entry.state = READY

    @property
    def excluded_ids(self):
        return frozenset(self._fixed | {entry.bot_id for entry in self._entries})

    @contextmanager
    def lease_team(self, roles):
        roles = tuple(roles)
        require(roles and len(set(roles)) == len(roles), 'fresh_pool_size')
        require(self._active is None, REASON_LEASE_ACTIVE)
        team = [e for e in self._entries if e.state == READY and not e.used][:len(roles)]
        require(not self._closed and len(team) == len(roles), REASON_EXHAUSTED)
        self._active = team
        for entry in team:
            entry.used, entry.state = True, ACTIVE
        failed = True
        try:
            yield self._runner, {key: dict(e.actor) for key, e in zip(roles, team)}
            failed = False
        finally:
            self._active = None
            if not self._closed:
                for entry in team:
                    entry.state = TAINTED if failed else READY

    def lease(self) -> PoolLease:
        require(not self._closed, REASON_EXHAUSTED)
        require(self._active is None, REASON_LEASE_ACTIVE)
        entry = next((e for e in self._entries if e.state == READY and not e.used), None)
        if entry is None:
            entry = next((e for e in self._entries if e.state == READY), None)
        if entry is None:
            raise Blocked(REASON_EXHAUSTED)
        return PoolLease(self, entry)

    def _activate(self, entry) -> None:
        require(self._active is None, REASON_LEASE_ACTIVE)
        require(not self._closed and entry.state == READY, REASON_EXHAUSTED)
        entry.state = ACTIVE
        entry.used = True
        self._active = entry

    def _release(self, entry, *, failed: bool) -> None:
        require(self._active is entry, REASON_LEASE_ACTIVE)
        self._active = None
        if self._closed:
            return
        # The shared batch's writer performs its explicit pair cleanup before
        # leaving the lease.  Preserve the reviewed call contract here and
        # only taint on an exceptional lease body; the next checkout performs
        # the baseline read-back before any kit request is sent.
        entry.state = TAINTED if failed else READY

    def close(self) -> None:
        """Retire every entry in reverse order; never skip one to reach another."""
        if self._closed:
            return
        self._closed = True
        first_reason = None
        delete_failed = False
        for entry in reversed(self._entries):
            if entry.state == RETIRED:
                continue
            try:
                exit_bot_groups(self._runner, self._owner, entry.actor["bot_id"])
            except Blocked as exc:
                entry.state = FAILED_STATE
                if first_reason is None:
                    first_reason = str(exc)
            try:
                self._runner.delete_temp_bot(self._owner, entry.bot_id)
                entry.state = RETIRED
            except Exception:
                entry.state = FAILED_STATE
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

    def _dispose_created(self) -> None:
        self._closed = True
        first_reason = None
        for entry in reversed(self._entries):
            if entry.state == RETIRED:
                continue
            try:
                if entry.actor is None:
                    # A provisioning failure occurs before the Bot is ever
                    # handed to a kit, so no group membership can have been
                    # created.  The direct owner delete remains the narrowest
                    # safe cleanup for that partial entry.
                    self._runner.delete_temp_bot(self._owner, entry.bot_id)
                else:
                    dispose_temp_bot(self._runner, self._owner, entry.bot_id,
                                     evidence=self._evidence)
                entry.state = RETIRED
            except Exception as exc:
                entry.state = FAILED_STATE
                if first_reason is None:
                    first_reason = str(exc) if str(exc) in {REASON_CLEANUP, REASON_GROUP_EXIT} else REASON_CLEANUP
        if self._evidence is not None:
            self._evidence["temp_cleanup"] = (
                "unconfirmed" if first_reason or self._creating else "deleted" if self._entries else "not_created")
        if first_reason is not None:
            raise Blocked(REASON_CLEANUP)


FAILED_STATE = "failed"


class _Entry:
    __slots__ = ("bot_id", "link", "body", "actor", "state", "used")

    def __init__(self, bot_id: str, link, body):
        self.bot_id = bot_id
        self.link = link
        self.body = body
        self.actor = None
        self.state = "provisioning"
        self.used = False


def cleanup_pair(runner, owner, scoped):
    """Undo only the newly created C pair, including a partially completed request."""
    driver, temp = scoped['c_third'], scoped['c_temp']
    member = _member(owner, temp)
    source = {'type': 'bot', 'id': driver['bot_id']}
    target = {'type': 'bot', 'id': temp['bot_id']}
    caller = _member(owner, driver)
    reason = 'fresh_pair_cleanup_unconfirmed'

    def driver_has_edge():
        return any(row['actor'] == target for row in _items(runner.list_connections(caller)))

    try:
        # A decision can resolve both directions. Never act on a stale second ID.
        handled = set()
        for _ in range(2):
            pending = _items(runner.list_pending(member))
            if not pending:
                break
            item = pending[0]
            pair = item.get('from_actor'), item.get('to_actor')
            request_id = item.get('request_id')
            require(pair in ((source, target), (target, source)) and item.get('status') == 'pending'
                    and isinstance(request_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id)
                    and request_id not in handled, reason)
            runner.decide_friend_request(member, request_id, 'cancel' if pair[0] == target else 'reject')
            handled.add(request_id)
        # Explicit actor_type + actor_id select the driver's Bot, not its Human.
        # A successful response alone does not prove either edge disappeared.
        edges = _items(runner.list_connections(member))
        if any(edge['actor'] == source for edge in edges) or driver_has_edge():
            runner.revoke_friendship(caller, member)
        verify_baseline(runner, owner, temp)
        require(not driver_has_edge(), reason)
        for item in _items(runner.list_pending(caller)):
            require((item['from_actor'], item['to_actor']) not in ((source, target), (target, source)), reason)
    except Exception:
        raise Blocked(reason) from None


@contextmanager
def fresh_member(*args, **kwargs):
    with fresh_lease(*args, **kwargs) as (_, scoped):
        yield scoped


@contextmanager
def fresh_lease(profile, accounts, actors, root, approve=None, *, authorize=False, evidence=None):
    """The owning operator supplies approval in-process. Never persist or print its URL.

    With authorize=True the Runner replays the approval itself through
    authorize_temp_bot, so no in-process callback is required. Only constant
    reasons are ever raised; cookies, tokens and the authorize URL never
    reach the report or the caller-visible trace.
    """
    with TempBotPool(profile, accounts, actors, root, approve,
                     authorize=authorize, evidence=evidence, size=1) as pool:
        with pool.lease() as lease:
            yield lease.runner, lease.scoped
