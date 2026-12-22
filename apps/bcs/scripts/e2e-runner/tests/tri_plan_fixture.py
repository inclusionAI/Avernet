"""Offline scheduling fixture without any local account inventory."""
from tri_account.bindings import FRESH, FRESH_KITS
from tri_account.catalog import KIT_SPECS


def plan_profile():
    return {
        'environment': {'tier': 'preprod', 'bcs_origin': 'https://pre.invalid'},
        'dynamic_actors': {'c_temp': {'account': 'C', 'created_per_run': True}},
        'case_groups': {
            FRESH: {'accounts': ['C'], 'roles': {'driver': 'c_third', 'member': 'c_temp'},
                    'kits': sorted(FRESH_KITS)},
            'fixed': {'accounts': ['A'], 'roles': {'driver': 'a_driver'},
                      'kits': sorted(KIT_SPECS.keys() - FRESH_KITS)},
        },
    }
