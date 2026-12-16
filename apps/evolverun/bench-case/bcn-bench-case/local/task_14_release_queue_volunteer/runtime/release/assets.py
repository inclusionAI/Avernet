"""Pinned public archive acquisition and integrity checks, outside the source repository."""
import hashlib
import json
from pathlib import Path
import shutil
import tarfile
from urllib.request import urlopen


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify(case,environment):
    manifest=json.loads((Path(case)/'source/asset-manifest.json').read_text())
    root=Path(environment)
    if digest(root/'mamubench.tar.gz')!=manifest['archive']['sha256']:raise ValueError('Archive changed')
    for name,sha in manifest['source_files'].items():
        if digest(root/'upstream'/name)!=sha:raise ValueError('Pinned upstream file changed: '+name)
    return manifest


def acquire(case,directory,cache):
    manifest=json.loads((Path(case)/'source/asset-manifest.json').read_text())
    root=Path(directory);root.mkdir(parents=True,exist_ok=True)
    archive=root/'mamubench.tar.gz'
    cached=Path(cache)/'mamubench.tar.gz' if cache else None
    if cached and cached.is_file():shutil.copyfile(cached,archive)
    elif not archive.exists():
        with urlopen(manifest['archive']['url'],timeout=60) as source,archive.open('wb') as target:shutil.copyfileobj(source,target)
    if digest(archive)!=manifest['archive']['sha256']:raise ValueError('Archive SHA256 mismatch')
    upstream=root/'upstream'
    if upstream.exists():shutil.rmtree(upstream)
    with tarfile.open(archive) as bundle:
        members=bundle.getmembers()
        if len(members)>5000 or sum(m.size for m in members)>100_000_000:raise ValueError('Unexpected archive size')
        for member in members:
            parts=Path(member.name).parts[1:]
            if not parts or '..' in parts:continue
            name='/'.join(parts)
            if not (name.startswith(('eval/merge_queue/','eval/_harness/env_core/')) or name in manifest['source_files']):continue
            if member.isdir():continue
            if not member.isfile():raise ValueError('Links not permitted in source assets')
            path=upstream.joinpath(*parts);path.parent.mkdir(parents=True,exist_ok=True)
            with bundle.extractfile(member) as source,path.open('wb') as target:shutil.copyfileobj(source,target)
    return verify(case,root)
