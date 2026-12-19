"""Download the pinned original simulator into an explicitly chosen private directory."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
from urllib.request import urlopen



def extract(archive, destination):
    with tarfile.open(archive) as bundle:
        members = bundle.getmembers()
        if len(members) > 5000 or sum(m.size for m in members) > 100_000_000:
            raise ValueError('Unexpected archive size')
        for member in members:
            parts = Path(member.name).parts[1:]
            if not parts or '..' in parts or Path(*parts).is_absolute(): continue
            name = '/'.join(parts)
            selected = name.startswith(('eval/personal_assistant/', 'eval/_harness/env_core/')) or name in (
                'LICENSE', 'THIRD_PARTY_NOTICES.md')
            if not selected or member.isdir(): continue
            if not member.isfile(): raise ValueError('Links are not permitted in upstream assets')
            target = destination.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.extractfile(member) as source, target.open('wb') as output:
                shutil.copyfileobj(source, output)


def main(case):
    CASE = Path(case).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--asset-cache', type=Path)
    parser.add_argument('--python', type=Path, help='Existing CPython 3.12.12; otherwise install with uv')
    args = parser.parse_args()
    root = args.directory.resolve()
    if root == CASE or CASE in root.parents: parser.error('Environment must be outside the public case directory')
    root.mkdir(parents=True, exist_ok=True)
    marker = root / 'environment.json'
    marker.unlink(missing_ok=True)
    raw = (CASE / 'source/asset-manifest.json').read_bytes()
    manifest = json.loads(raw)
    archive = root / 'mamubench.tar.gz'
    cached = args.asset_cache / 'mamubench.tar.gz' if args.asset_cache else None
    if cached and cached.is_file(): shutil.copyfile(cached, archive)
    elif not archive.is_file():
        with urlopen(manifest['archive']['url'], timeout=60) as source, archive.open('wb') as output:
            shutil.copyfileobj(source, output)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != manifest['archive']['sha256']:
        raise ValueError('Pinned archive SHA256 mismatch')
    upstream = root / 'upstream'
    if upstream.exists(): shutil.rmtree(upstream)
    extract(archive, upstream)
    for name, expected in manifest['source_files'].items():
        if hashlib.sha256((upstream / name).read_bytes()).hexdigest() != expected:
            raise ValueError('Upstream file hash mismatch: ' + name)
    if args.python:
        python = args.python.resolve()
    else:
        subprocess.run(['uv', '--system-certs', '--no-config', 'python', 'install',
                        manifest['python_version'], '--install-dir', str(root / 'python'),
                        '--no-bin', '--cache-dir', str(root / 'uv-cache')], check=True)
        candidates = list((root / 'python').glob('cpython-3.12.12-*/bin/python3.12'))
        if len(candidates) != 1: raise ValueError('Cannot resolve the installed Python')
        python = candidates[0].absolute()
    version = subprocess.check_output([str(python), '-I', '-B', '-c',
                                      'import platform;print(platform.python_version())'], text=True).strip()
    if version != manifest['python_version']: raise ValueError('Expected CPython 3.12.12')
    subprocess.run([str(python), '-I', '-B', str(CASE / 'runtime/controls.py'), '--upstream', str(upstream)], check=True)
    metadata = {'schema_version': 1, 'asset_manifest_sha256': hashlib.sha256(raw).hexdigest(),
                'python': str(python), 'python_version': version, 'controls_passed': True}
    marker.write_text(json.dumps(metadata, indent=2) + '\n')
    print('Prepared pinned shopping simulator; scripted controls passed: ' + str(root), flush=True)
