"""Explicit one-time network setup. All downloads, Python and packages stay in the selected directory."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys

CASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CASE.parent))

from task_11_click_parallel_development.runtime.coding_lib.patches import digest, extract_base, read_source
from task_11_click_parallel_development.runtime.coding_lib.processes import clean_env, execute
from task_11_click_parallel_development.runtime.coding_lib.verify import test_report, verify_feature


def checked(argv, cwd, env, timeout=180):
    result = execute(argv, cwd, timeout=timeout, env=env)
    if result['returncode'] or result['timed_out']:
        raise RuntimeError(result['output'][-2500:])
    return result['output']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--python', type=Path)
    parser.add_argument('--asset-cache', type=Path)
    args = parser.parse_args()
    case = CASE
    raw = (case / 'source/asset-manifest.json').read_bytes()
    manifest = json.loads(raw)
    directory = args.directory.absolute()
    if directory.is_relative_to(case):
        raise ValueError('Environment must be outside the case source directory')
    directory.mkdir(parents=True, exist_ok=True)
    assets = directory / 'assets'
    assets.mkdir(exist_ok=True)
    env = clean_env()
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy'):
        if key in os.environ:
            env[key] = os.environ[key]
    curl, uv = shutil.which('curl'), shutil.which('uv')
    if not curl or not uv:
        raise ValueError('curl and uv are required for explicit setup')
    for name, item in manifest['assets'].items():
        target = assets / name
        if target.is_file() and digest(target.read_bytes()) == item['sha256']:
            continue
        cached = args.asset_cache / name if args.asset_cache else None
        if cached and cached.is_file() and digest(cached.read_bytes()) == item['sha256']:
            shutil.copyfile(cached, target)
        else:
            partial = target.with_suffix(target.suffix + '.partial')
            checked([curl, '--fail', '--location', '--silent', '--show-error', '--retry', '2',
                     '--max-time', '120', item['url'], '--output', partial], directory, env)
            if digest(partial.read_bytes()) != item['sha256']:
                partial.unlink()
                raise ValueError('Downloaded asset hash mismatch: ' + name)
            partial.replace(target)
        print('Asset ready: ' + name, flush=True)
    cache = directory / 'cache'
    if args.python:
        python = args.python.absolute()
    else:
        checked([uv, '--system-certs', '--no-config', 'python', 'install', manifest['python_version'],
                 '--install-dir', directory / 'python', '--no-bin', '--cache-dir', cache], directory, env)
        python = next((directory / 'python').glob('cpython-' + manifest['python_version'] + '-*/bin/python3.11'))
    version = checked([python, '-I', '-c', 'import sys;print(".".join(map(str,sys.version_info[:3])))'], directory, env).strip()
    if version != manifest['python_version']:
        raise ValueError('Expected Python ' + manifest['python_version'])
    venv = directory / 'venv'
    if not (venv / 'bin/python').exists():
        checked([uv, '--system-certs', '--no-config', 'venv', '--python', python, venv,
                 '--cache-dir', cache], directory, env)
    test_python = venv / 'bin/python'
    checked([uv, '--system-certs', '--no-config', 'pip', 'install', '--python', test_python,
             '--index-url', 'https://pypi.org/simple', '--cache-dir', cache,
             '-r', case / 'source/requirements.lock'], directory, env)
    controls = directory / 'controls'
    controls.mkdir(exist_ok=True)
    baseline_dir = controls / 'baseline/repo'
    if baseline_dir.exists():
        shutil.rmtree(baseline_dir)
    baseline_dir = extract_base(assets / 'click-base.tar.gz', baseline_dir)
    baseline = test_report(baseline_dir, test_python, controls / 'baseline')
    if not baseline['passed']:
        raise ValueError('Original baseline tests failed; see controls/baseline/pytest.log')
    negatives = {}
    source = read_source(baseline_dir)
    for feature in (1, 4):
        destination = controls / f'feature{feature}'
        if destination.exists():
            shutil.rmtree(destination)
        check = verify_feature(assets / 'click-base.tar.gz', source,
                               assets / f'feature{feature}-tests.patch', test_python, destination)
        if check['passed'] or check['timed_out'] or check['collected'] != check['expected_count']:
            raise ValueError('Negative control did not distinguish feature ' + str(feature))
        negatives[str(feature)] = check
    metadata = {'schema_version': 1, 'asset_manifest_sha256': digest(raw),
                'python': str(test_python), 'python_version': version,
                'baseline': baseline, 'negative_controls': negatives}
    (directory / 'environment.json').write_text(json.dumps(metadata, indent=2))
    print('Environment prepared: ' + str(directory), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
