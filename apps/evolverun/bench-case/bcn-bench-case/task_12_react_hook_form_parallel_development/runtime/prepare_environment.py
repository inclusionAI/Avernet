"""Explicit setup: pinned public assets, Node, pnpm and frozen-lockfile dependencies."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import tarfile
import sys

CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))

from task_12_react_hook_form_parallel_development.runtime.coding_lib.patches import digest, extract_base, read_source
from task_12_react_hook_form_parallel_development.runtime.coding_lib.processes import clean_env, execute
from task_12_react_hook_form_parallel_development.runtime.coding_lib.verify import attach_dependencies, test_report, verify_feature


def checked(argv, cwd, env, timeout=300):
    result = execute(argv, cwd, timeout=timeout, env=env)
    if result['returncode'] or result['timed_out']:
        raise RuntimeError(result['output'][-3000:])
    return result['output']


def download(assets, name, item, cache, env):
    target = assets / name
    if target.is_file() and not target.is_symlink() and digest(target.read_bytes()) == item['sha256']:
        return target
    source = cache / name if cache else None
    if source and source.is_file() and digest(source.read_bytes()) == item['sha256']:
        shutil.copyfile(source, target)
    else:
        partial = target.with_suffix(target.suffix + '.partial')
        checked([shutil.which('curl'), '--fail', '--location', '--silent', '--show-error',
                 '--retry', '2', '--max-time', '120', item['url'], '--output', partial], assets, env)
        if digest(partial.read_bytes()) != item['sha256']:
            partial.unlink()
            raise ValueError('Downloaded asset hash mismatch: ' + name)
        partial.replace(target)
    print('Asset ready: ' + name, flush=True)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--asset-cache', type=Path)
    parser.add_argument('--pnpm-store', type=Path, help='Optional existing public-package content store')
    args = parser.parse_args()
    case = CASE
    directory = args.directory.resolve()
    if directory.is_relative_to(case):
        raise ValueError('Environment must be outside the case source directory')
    directory.mkdir(parents=True, exist_ok=True)
    raw = (case / 'source/asset-manifest.json').read_bytes()
    manifest = json.loads(raw)
    machine = {'aarch64': 'arm64', 'x86_64': 'x64'}.get(platform.machine(), platform.machine())
    target_platform = platform.system().lower() + '-' + machine
    node_asset = manifest['tools']['node'].get(target_platform)
    if node_asset is None:
        raise ValueError('Unsupported Node platform: ' + target_platform)
    if not shutil.which('curl'):
        raise ValueError('curl is required for explicit setup')
    env = clean_env()
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy'):
        if key in os.environ:
            env[key] = os.environ[key]
    assets = directory / 'assets'
    assets.mkdir(exist_ok=True)
    items = dict(manifest['assets'])
    for tool in (node_asset, manifest['tools']['pnpm']):
        items[tool['name']] = tool
    for name, item in items.items():
        download(assets, name, item, args.asset_cache, env)
    node = directory / 'node/bin/node'
    node.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(assets / node_asset['name']) as archive:
        member = archive.getmember('node-v' + manifest['node_version'] + '-' + target_platform + '/bin/node')
        if not member.isfile() or not 0 < member.size < 150_000_000:
            raise ValueError('Unexpected Node executable')
        node.write_bytes(archive.extractfile(member).read())
        node.chmod(0o755)
    pnpm_dir = directory / 'pnpm'
    if pnpm_dir.exists():
        shutil.rmtree(pnpm_dir)
    extract_base(assets / manifest['tools']['pnpm']['name'], pnpm_dir)
    env.update(PATH=str(node.parent) + os.pathsep + os.defpath, NODE_OPTIONS='--use-system-ca',
               CYPRESS_INSTALL_BINARY='0', HUSKY='0', NO_UPDATE_NOTIFIER='1',
               NPM_CONFIG_USERCONFIG=os.devnull, NPM_CONFIG_GLOBALCONFIG=os.devnull)
    if checked([node, '--version'], directory, env).strip() != 'v' + manifest['node_version']:
        raise ValueError('Node version mismatch')
    pnpm = pnpm_dir / 'bin/pnpm.cjs'
    if checked([node, pnpm, '--version'], directory, env).strip() != manifest['pnpm_version']:
        raise ValueError('pnpm version mismatch')
    project = directory / 'dependencies'
    if not project.exists():
        extract_base(assets / 'react-base.tar.gz', project)
    if digest((project / 'pnpm-lock.yaml').read_bytes()) != manifest['lockfile_sha256']:
        raise ValueError('Dependency project lockfile mismatch')
    store = args.pnpm_store.resolve() if args.pnpm_store else directory / 'store'
    checked([node, pnpm, 'install', '--frozen-lockfile', '--ignore-scripts',
             '--registry=https://registry.npmjs.org', '--store-dir', store], project, env, 600)
    print('Frozen dependencies installed; running controls', flush=True)
    controls = directory / 'controls'
    controls.mkdir(exist_ok=True)
    baseline_dir = controls / 'baseline'
    if baseline_dir.exists():
        shutil.rmtree(baseline_dir)
    baseline = extract_base(assets / 'react-base.tar.gz', baseline_dir / 'repo')
    attach_dependencies(baseline, project / 'node_modules')
    positive = test_report(baseline, node, baseline_dir)
    if not positive['passed']:
        raise ValueError('Original Jest or TypeScript baseline failed; see controls/baseline')
    negatives = {}
    for feature in (2, 6):
        destination = controls / f'feature{feature}'
        if destination.exists():
            shutil.rmtree(destination)
        result = verify_feature(assets / 'react-base.tar.gz', read_source(baseline),
                                assets / f'feature{feature}-tests.patch', node,
                                project / 'node_modules', destination)
        expected = 20 if feature == 2 else 22
        log = (destination / 'jest.log').read_text()
        known_baseline_crash = bool(feature == 6 and result['returncode'] == 1
                                    and result['collected'] == 0
                                    and 'JestAssertionError' in log
                                    and 'TypeError: onValid is not a function' in log)
        result['known_baseline_oracle_crash'] = known_baseline_crash
        if (result['jest_passed'] or result['timed_out']
                or not (result['collected'] == expected or known_baseline_crash)):
            raise ValueError('Original negative control did not distinguish feature ' + str(feature))
        negatives[str(feature)] = result
    metadata = {'schema_version': 1, 'asset_manifest_sha256': digest(raw),
                'node_version': manifest['node_version'], 'node_platform': target_platform,
                'pnpm_version': manifest['pnpm_version'], 'baseline': positive,
                'negative_controls': negatives}
    (directory / 'environment.json').write_text(json.dumps(metadata, indent=2))
    print('Environment prepared: ' + str(directory), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
