"""Case-owned composition root; business tools and scoring remain unchanged."""
from adapters.local.runtime import create_runtime as create_delegate
from .release.local import LocalRelease
from .release.runtime import ReleaseRuntime
from .case_config import SPEC


def create_runtime(*, config, source, output, case_root, environment):
    delegate = create_delegate(config | {'a2a_business_tools': ('write', 'edit', 'exec')}, source, output)
    business = LocalRelease(case_root, environment, output.directory, SPEC)
    def workspaces():
        resolved = {role: delegate.team.root / 'workspaces' / profile
                    for role, profile in delegate.team.mapping.items()}
        if config.get('strategy') == 'solo':
            return {'solo': resolved[config['entry_member']]}
        return resolved
    return ReleaseRuntime(delegate, business, workspaces, output)
