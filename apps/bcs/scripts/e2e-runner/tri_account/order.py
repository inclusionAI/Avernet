"""Offline and live execution share one stable phase ordering."""
from .bindings import DYNAMIC
from .catalog import KIT_SPECS

TRIO = 'kit-operator-temp-trio'
READS = ('kit-edge-admission', 'kit-edge-bot-search', 'kit-network-read')
SHARED_ORDER = ('kit-edge-friend-conn', 'kit-edge-friend-requests', 'kit-friend')
EDGE = {'kit-edge-friend-mutation': 3, 'kit-b19-private-friend-reject': 1,
        'kit-b6-owner-friend-roster': 1, 'kit-b20-discover-branches': 2}


def schedule(groups, requested=None):
    selected = set(requested or KIT_SPECS)
    phases = [('fixed_read', READS), ('shared_pair', SHARED_ORDER), ('operator_trio', (TRIO,)),
              ('edge_peers', EDGE)]
    remaining = [k for k in KIT_SPECS if k in selected and not any(k in kits for _, kits in phases)]
    phases.extend([('independent', [k for k in remaining if groups[k]['label'] != DYNAMIC]),
                   ('cross_account', [k for k in remaining if groups[k]['label'] == DYNAMIC])])
    for phase, kits in phases:
        for kit in kits:
            if kit in selected:
                yield {'kit': kit, 'phase': phase,
                       'temp_slots': (3 if kit == TRIO else 1 + EDGE[kit] if kit in EDGE
                                      else int(kit in SHARED_ORDER))}
