"""Case-owned composition of the native runtime and original trip simulator."""
from adapters.local.runtime import create_runtime as create_delegate
from .travel.local import LocalTravel
from .travel.runtime import TravelRuntime
from .travel_lib.identity import SPEC

def create_runtime(*, config, source, output, case_root, environment):
    delegate = create_delegate(config | {'a2a_business_tools': ('exec',)}, source, output)
    business = LocalTravel(case_root, environment, output.directory, SPEC)
    def workspaces():
        resolved = {role: delegate.team.root / 'workspaces' / profile
                    for role, profile in delegate.team.mapping.items()}
        if config.get('strategy') == 'solo':
            return {'solo': resolved[config['entry_member']]}
        return resolved
    return TravelRuntime(delegate, business, workspaces, output)
