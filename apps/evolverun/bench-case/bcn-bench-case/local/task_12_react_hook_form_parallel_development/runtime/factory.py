"""Case-owned composition root; business tools and scoring remain unchanged."""
from adapters.local.runtime import create_runtime as create_delegate
from .coding_lib.environment import CodeEnvironment
from .coding_lib.runtime import CodingRuntime


def create_runtime(*, config, source, output, case_root, environment):
    delegate = create_delegate(config | {'a2a_business_tools': ('write', 'edit', 'exec')}, source, output)
    business = CodeEnvironment(case_root, environment, output.directory)
    def workspaces():
        resolved = {role: delegate.team.root / 'workspaces' / profile
                    for role, profile in delegate.team.mapping.items()}
        if config.get('strategy') == 'solo':
            return {'solo': resolved[config['entry_member']]}
        return resolved
    return CodingRuntime(delegate, business, workspaces, output)
