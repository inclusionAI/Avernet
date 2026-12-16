"""Trusted post-execution merge of two frozen peer sources; no third coding Agent."""
from pathlib import Path
import tempfile

from .patches import extract_base, read_source, tree_digest, overlay_source, make_patch, digest
from .processes import execute, git, init_git
from .verify import verify_feature


def merge_sources(archive, left, right, scratch):
    with tempfile.TemporaryDirectory(dir=scratch, prefix='peer-merge-') as temporary:
        project = extract_base(archive, Path(temporary) / 'repo')
        init_git(project)
        base = 'peer-base'
        git(project, 'branch', base, 'HEAD')
        for branch, source in (('peer-a', left), ('peer-b', right)):
            git(project, 'checkout', '--quiet', '-b', branch, base)
            overlay_source(project, source)
            git(project, 'add', '--all', 'src')
            git(project, '-c', 'user.name=Peer evaluator', '-c', 'user.email=peer@example.invalid',
                'commit', '--quiet', '--allow-empty', '-m', branch)
        git(project, 'checkout', '--quiet', 'peer-a')
        merged = execute(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'user.name=Peer evaluator',
                          '-c', 'user.email=peer@example.invalid', 'merge', '--no-commit', '--no-ff', 'peer-b'], project)
        if merged['timed_out'] or merged['returncode'] not in (0, 1):
            raise RuntimeError('Trusted Git merge failed; inspect merge output')
        if merged['returncode'] == 1:
            return None, merged['output']
        return read_source(project), merged['output']


def capture_merged(environment, workspaces, artifacts, data):
    target = Path(artifacts) / 'code/peer_merge';target.mkdir()
    if not all(data['roles'].get(a, {}).get('valid') is True for a in ('developer_a', 'developer_b')):
        data['merge'] = {'status': 'missing_valid_source'};return
    sources = {a: read_source(Path(workspaces[a]) / 'repo') for a in ('developer_a', 'developer_b')}
    inputs = {a: tree_digest(s) for a, s in sources.items()}
    if any(inputs[a] != data['roles'][a]['source_sha256'] for a in inputs):
        raise RuntimeError('Peer source changed after its frozen snapshot')
    source, log = merge_sources(environment.archive, sources['developer_a'], sources['developer_b'], target)
    (target / 'merge.log').write_text(log)
    data['merge'] = {'status': 'clean' if source is not None else 'conflict', 'inputs': inputs,
                     'strategy': 'git-three-way; no model resolver or first-peer fallback'}
    if source is None:return
    patch = make_patch(environment.archive, source, target)
    (target / 'changes.patch').write_bytes(patch)
    data['merge'].update(source_sha256=tree_digest(source), patch_sha256=digest(patch))
    data['verification']['peer_merge'] = {}
    for feature in environment.manifest['features']:
        data['verification']['peer_merge'][str(feature)] = verify_feature(
            environment.archive, source, environment.assets / f'feature{feature}-tests.patch',
            environment.node, environment.dependencies, target / f'feature{feature}')
