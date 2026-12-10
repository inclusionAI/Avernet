"""CLI composition root for trusted, Case-owned business runtime factories."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time

from .environment_cache import EnvironmentCache
from .runtime import create_runtime


def load_runtime_spec(case_root):
    root = Path(case_root).expanduser().resolve()
    path = root / 'runtime.json'
    if not path.exists():
        return None
    if path.is_symlink():
        raise ValueError('Case runtime manifest must be an ordinary file')
    raw = path.read_bytes()
    spec = json.loads(raw)
    required = {'version', 'factory', 'prepare', 'asset_manifest', 'reuse_directories'}
    if not isinstance(spec, dict) or set(spec) != required or type(spec['version']) is not int or spec['version'] != 1:
        raise ValueError('Expected Case runtime manifest version 1 with explicit fields')
    for key in ('factory', 'prepare', 'asset_manifest'):
        value = spec[key]
        if not isinstance(value, str) or not value or Path(value).is_absolute() or '..' in Path(value).parts:
            raise ValueError('Case runtime paths must be relative files within the Case')
        local = root / value
        if local.is_symlink() or not local.is_file() or not local.resolve().is_relative_to(root):
            raise ValueError('Missing or invalid Case runtime file: ' + value)
        if key in ('factory', 'prepare') and local.suffix != '.py':
            raise ValueError('Case factory and preparation entry must be Python files')
        spec[key] = local
    reuse = spec['reuse_directories']
    if not isinstance(reuse, list) or any(not isinstance(v, str) or not v or Path(v).is_absolute()
                                        or '..' in Path(v).parts for v in reuse):
        raise ValueError('Reuse directories must be repository-relative paths')
    spec['sha256'] = hashlib.sha256(raw).hexdigest()
    return spec


def load_factory(case_root, spec):
    # A unique package keeps Click/React coding_lib and per-Case configs distinct.
    name = '_clawbench_case_' + hashlib.sha256(str(case_root).encode()).hexdigest()[:24]
    module_spec = importlib.util.spec_from_file_location(name, spec['factory'],
                                                       submodule_search_locations=[str(spec['factory'].parent)])
    if module_spec is None or module_spec.loader is None:
        raise ValueError('Cannot load Case runtime factory')
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[name] = module
    previous = sys.path[:]
    try:
        # Preserve existing absolute Case imports without a persistent path mutation.
        sys.path.insert(0, str(case_root.parent))
        module_spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    finally:
        sys.path[:] = previous
    factory = getattr(module, 'create_runtime', None)
    if not callable(factory):
        raise ValueError('Case module must export create_runtime')
    return factory


def create_case_runtime(config, source, output, case_root, case_id, *, environment=None):
    case_root = Path(case_root).expanduser().resolve()
    spec = load_runtime_spec(case_root)
    if spec is None:
        if environment is not None:
            raise ValueError('This Case does not declare a business environment')
        return create_runtime(config, source, output)
    return ManagedCaseRuntime(config, source, output, case_root, case_id, spec, environment)


class ManagedCaseRuntime:
    """Prepare dependencies inside the existing Runner lifecycle, before any actors start."""
    def __init__(self, config, source, output, case_root, case_id, spec, environment):
        self.config, self.source, self.output = config, source, output
        self.case_root, self.spec = case_root, spec
        self.cache = EnvironmentCache(case_root, case_id, spec, config, output, environment)
        self.delegate = None
        self.metadata = {'strategy': config.get('strategy', 'manager-worker').replace('-', '_')}

    def prepare(self):
        began = time.monotonic()
        directory, origin = self.cache.ensure()
        factory = load_factory(self.case_root, self.spec)
        self.delegate = factory(config=self.config, source=self.source, output=self.output,
                                case_root=self.case_root, environment=directory)
        self.metadata = self.delegate.metadata
        self.metadata['case_environment'] = {
            'directory': str(directory), 'origin': origin, 'cache_key': self.cache.key,
            'asset_manifest_sha256': self.cache.manifest_sha, 'runtime_spec_sha256': self.spec['sha256'],
            'factory_sha256': hashlib.sha256(self.spec['factory'].read_bytes()).hexdigest(),
            'preparation_seconds': time.monotonic() - began,
        }
        self.delegate.prepare()

    def submit(self, prompt, entry_member):
        if self.delegate is None:
            raise RuntimeError('Case runtime has not been prepared')
        return self.delegate.submit(prompt, entry_member)

    def poll(self, timeout):
        if self.delegate is None:
            raise RuntimeError('Case runtime has not been prepared')
        return self.delegate.poll(timeout)

    def quiesce(self, reason):
        if self.delegate is None:
            return {'evidence_stable': False, 'environment_preparation_stopped': self.cache.stopped}
        return self.delegate.quiesce(reason)

    def collect(self):
        if self.delegate is None:
            return {'messages': [], 'session': {}, 'summary': {'evidence_complete': False}}
        return self.delegate.collect()

    def release(self):
        try:
            result = self.delegate.release() if self.delegate else {'resources_released': True}
        finally:
            self.cache.stop()
        result['environment_preparation_stopped'] = self.cache.stopped
        result['resources_released'] = bool(result.get('resources_released') and self.cache.stopped)
        return result
