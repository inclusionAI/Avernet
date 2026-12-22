"""Serial station registration: bounded, protected identities and exact cleanup receipts."""
from contextlib import ExitStack
import re

from bcs_e2e.edge_friend_mutation_case_run import dual_edge_friend_mutation_case_run
from bcs_e2e.write_transport_friend import CLEANUP_FAILURE_PHASES, station_auth
from .bindings import require
from .catalog import KIT_SPECS
from .fresh import TempBotPool
from .order import EDGE
from .preflight import gate, peer_ids
from .pool import member_of


class PeerGuard:
    def __init__(self, kit, owner, excluded):
        self.tags = {
            'kit-edge-friend-mutation': ('cancel', 'reject', 'accept'),
            'kit-b19-private-friend-reject': ('connect-private-discover',),
            'kit-b6-owner-friend-roster': ('revoke',),
            'kit-b20-discover-branches': ('error-branches', 'error-pending'),
        }[kit]
        require(len(self.tags) == EDGE[kit], 'station_budget')
        self.owner = owner
        self.excluded = set(excluded)
        self.claimed = 0
        self.pending = None

    def reserve(self, tag):
        require(self.pending is None and self.claimed < len(self.tags)
                and self.tags[self.claimed] == tag, 'station_budget')
        self.pending = tag

    def claim(self, tag, bot_id):
        bare, sep, suffix = bot_id.partition(':')
        require(self.pending == tag and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', bare)
                and bare not in self.excluded
                and (not sep or suffix == self.owner), 'station_identity')
        self.excluded.add(bare)
        self.claimed += 1
        self.pending = None

    def verify(self, receipt):
        require(self.pending is None and isinstance(receipt, dict) and receipt.get('status') == 'PASS'
                and receipt.get('operation') == 'cleanup_registered_bots'
                and receipt.get('failure_phases') in (None, [], ())
                and type(receipt.get('failure_count')) is int
                and receipt.get('disposition') == 'REGISTERED_BOTS_DELETED_404_VERIFIED'
                and receipt.get('failure_count') == 0
                and all(type(receipt.get(k)) is int and receipt[k] == self.claimed for k in
                        ('attempted_count', 'deleted_count', 'verified_count')), 'station_cleanup_unconfirmed')


def driver_snapshot(runner, owner, driver):
    actor = member_of(owner, driver)
    friends = peer_ids(runner.list_connections(actor), pending=False)
    pending = peer_ids(runner.list_pending(actor), pending=True)
    require(friends is not None and pending is not None, 'station_driver_unverified')
    return friends, pending


def record_station_result(row, report):
    # Project only safe labels and counts, even when cleanup blocks the kit.
    case = report.get('case')
    if isinstance(case, dict):
        status = case.get('status')
        row['station_case_status'] = status if status in ('PASS', 'FAIL', 'BLOCKED') else 'UNKNOWN'
        steps = case.get('steps')
        if isinstance(steps, list):
            row.update(steps=len(steps), step_pass=sum(isinstance(s, dict) and s.get('status') == 'PASS'
                                                       for s in steps))
    receipt = report.get('cleanup')
    if isinstance(receipt, dict):
        phases = receipt.get('failure_phases')
        if isinstance(phases, list):
            row['station_failure_phases'] = [p for p in CLEANUP_FAILURE_PHASES if p in phases]
        for key in ('attempted_count', 'deleted_count', 'verified_count', 'failure_count'):
            n = receipt.get(key)
            if type(n) is int and n >= 0:
                row['station_' + key] = n


def run_peers(profile, accounts, actors, root, row, group, checks, run_id, compile_kit):
    kit = row['kit']
    spec = KIT_SPECS[kit]
    snapshot = root / 'profiles' / kit
    with TempBotPool(profile, accounts, actors, root, authorize=True, evidence=row,
                     extra_slots=EDGE[kit]) as pool:
        with pool.lease() as (runner, scoped):
            data, values, changed = compile_kit(kit, group, profile, accounts, scoped, snapshot)
            legacy = {**checks['legacy'], 'c_temp': {'count': 0, 'visibility': 'protected'}}
            reason = gate(spec, group, data, {**checks, 'legacy': legacy})
            require(not reason, reason or 'fresh_bot_baseline')
            guard = PeerGuard(kit, accounts['C']['user_id'], pool.excluded_ids)
            driver = (runner, accounts['C'], scoped['c_third'])
            before = driver_snapshot(*driver)
            row.update(bound=True, changed_names=changed, station_cleanup='unconfirmed')
            # Do not kill a subprocess at the parent timeout while its finally owns cleanup.
            with ExitStack() as stack:
                for key, value in values.items():
                    stack.enter_context(station_auth(key, value))
                row['executed'] = True
                report = dual_edge_friend_mutation_case_run(
                    profile_path=snapshot / spec.profile, station_profile_path=snapshot / spec.station,
                    case_key=spec.extra[1], state_dir=root / 'runs' / kit, run_id=run_id,
                    allow_write=True, confirm_run_id=run_id, registration_guard=guard)
            record_station_result(row, report)
            receipt = report.get('cleanup')
            unchanged = before == driver_snapshot(*driver)
            row['station_driver'] = 'unchanged' if unchanged else 'changed'
            guard.verify(receipt)
            require(unchanged and report.get('resource_disposition') == receipt['disposition'],
                    'station_cleanup_unconfirmed')
            row.update(station_cleanup='verified', peers_verified=guard.claimed)
            require(report['status'] == 'PASS' and guard.claimed == EDGE[kit], 'station_case_blocked')
    row.update(status='PASS', category='station_verified', steps=1, step_pass=1)
