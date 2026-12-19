"""Verify/reuse a local MAMUBench archive and Python before considering a download."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import urlopen

from .support.prepare_environment import extract


def main(case):
    case = Path(case).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--asset-cache', type=Path)
    parser.add_argument('--python', type=Path)
    parser.add_argument('--source-environment', type=Path)
    args = parser.parse_args()
    root = args.directory.resolve()
    if root == case or case in root.parents:
        parser.error('Environment must be outside the public Case directory')
    root.mkdir(parents=True, exist_ok=True)
    marker = root / 'environment.json'
    previous = json.loads(marker.read_text()) if marker.is_file() else {}
    marker.unlink(missing_ok=True)
    raw = (case / 'source/asset-manifest.json').read_bytes()
    manifest = json.loads(raw)
    repository = next(p for p in case.parents if (p / 'apps/evolverun').is_dir())
    candidates = [root] + ([args.source_environment.resolve()] if args.source_environment else []) + [
        repository / 'work/environments' / ('case' + number) for number in ('15', '16', '11', '12')]
    python = args.python.resolve() if args.python else None
    source = None
    for candidate in candidates:
        archive = candidate / 'mamubench.tar.gz'
        if archive.is_file() and hashlib.sha256(archive.read_bytes()).hexdigest() == manifest['archive']['sha256']:
            if source is None:
                source = candidate
            if python is None and (candidate == root or (candidate / 'environment.json').is_file()):
                metadata = previous if candidate == root else json.loads((candidate / 'environment.json').read_text())
                existing = metadata.get('python')
                if isinstance(existing, str) and Path(existing).is_file():
                    version = subprocess.check_output([existing, '-I', '-B', '-c',
                        'import platform;print(platform.python_version())'], text=True).strip()
                    if version == manifest['python_version']:
                        python = Path(existing)
            if python is not None:
                break
    archive = root / 'mamubench.tar.gz'
    cached = args.asset_cache / 'mamubench.tar.gz' if args.asset_cache else None
    origin = 'existing archive'
    if cached and cached.is_file():
        if cached.resolve() != archive:
            shutil.copyfile(cached, archive)
        origin = 'asset cache'
    elif source is not None:
        if (source / 'mamubench.tar.gz').resolve() != archive:
            shutil.copyfile(source / 'mamubench.tar.gz', archive)
        origin = 'validated local environment'
    elif not archive.is_file():
        with urlopen(manifest['archive']['url'], timeout=60) as response, archive.open('wb') as stream:
            shutil.copyfileobj(response, stream)
        origin = 'pinned download'
    if hashlib.sha256(archive.read_bytes()).hexdigest() != manifest['archive']['sha256']:
        raise ValueError('Pinned MAMUBench archive SHA256 mismatch')
    upstream = root / 'upstream'
    if upstream.exists():
        shutil.rmtree(upstream)
    extract(archive, upstream)
    for name, digest in manifest['source_files'].items():
        if hashlib.sha256((upstream / name).read_bytes()).hexdigest() != digest:
            raise ValueError('Upstream file hash mismatch: ' + name)
    if python is None:
        subprocess.run(['uv', '--system-certs', '--no-config', 'python', 'install',
                        manifest['python_version'], '--install-dir', str(root / 'python'),
                        '--no-bin', '--cache-dir', str(root / 'uv-cache')], check=True)
        matches = list((root / 'python').glob('cpython-3.12.12-*/bin/python3.12'))
        if len(matches) != 1:
            raise ValueError('Cannot resolve pinned Python')
        python = matches[0].absolute()
    version = subprocess.check_output([str(python), '-I', '-B', '-c',
        'import platform;print(platform.python_version())'], text=True).strip()
    if version != manifest['python_version']:
        raise ValueError('Expected pinned CPython ' + manifest['python_version'])
    subprocess.run([str(python), '-I', '-B', str(case / 'runtime/controls.py'),
                    '--upstream', str(upstream)], check=True)
    marker.write_text(json.dumps({'schema_version': 1, 'asset_manifest_sha256': hashlib.sha256(raw).hexdigest(),
        'python': str(python), 'python_version': version, 'controls_passed': True,
        'asset_origin': origin}, indent=2) + '\n')
    print('Prepared pinned travel simulator; scripted controls passed; ' + origin, flush=True)
