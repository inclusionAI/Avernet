"""Prepare separate TypeScript workspaces and verify snapshots after actors stop."""
import json
from pathlib import Path
import shutil

from .patches import digest, extract_base, make_patch, read_source, tree_digest
from .processes import execute, init_git
from .submissions import read_submission
from .verify import attach_dependencies, verify_feature

FEATURES = {'developer_a': 2, 'developer_b': 6}


class CodeEnvironment:
    def __init__(self, case, environment, run_dir):
        self.case, self.directory, self.run_dir = Path(case), Path(environment), Path(run_dir)
        self.manifest_bytes = (self.case / 'source/asset-manifest.json').read_bytes()
        self.manifest = json.loads(self.manifest_bytes)
        self.manifest_sha = digest(self.manifest_bytes)
        self.metadata = json.loads((self.directory / 'environment.json').read_text())
        self.assets = self.directory / 'assets'
        self.archive = self.assets / 'react-base.tar.gz'
        self.node = self.directory / 'node/bin/node'
        self.dependencies = self.directory / 'dependencies/node_modules'

    def preflight(self):
        if (self.metadata.get('schema_version') != 1
                or self.metadata.get('asset_manifest_sha256') != self.manifest_sha
                or self.metadata.get('baseline', {}).get('passed') is not True):
            raise ValueError('Prepare this case environment before running')
        self.check_assets()
        probe = execute([self.node, '--version'], self.directory)
        if probe['returncode'] or probe['output'].strip() != 'v' + self.manifest['node_version']:
            raise ValueError('Prepared Node version changed')
        if not (self.dependencies / 'jest/bin/jest.js').is_file():
            raise ValueError('Prepared Jest dependencies missing')
        if digest((self.directory / 'dependencies/pnpm-lock.yaml').read_bytes()) != self.manifest['lockfile_sha256']:
            raise ValueError('Prepared dependency lockfile changed')

    def check_assets(self):
        items = dict(self.manifest['assets'])
        node = self.manifest['tools']['node'][self.metadata['node_platform']]
        for tool in (node, self.manifest['tools']['pnpm']):
            items[tool['name']] = tool
        for name, item in items.items():
            path = self.assets / name
            if path.is_symlink() or digest(path.read_bytes()) != item['sha256']:
                raise ValueError('Runtime asset hash mismatch: ' + name)

    def prepare(self, workspaces):
        if set(workspaces) not in ({'developer'}, {'developer_a', 'developer_b'}):
            raise ValueError('Unexpected code workspace mapping')
        for role, workspace in workspaces.items():
            workspace = Path(workspace)
            project = extract_base(self.archive, workspace / 'repo')
            base_ref = init_git(project)
            attach_dependencies(project, self.dependencies)
            private = workspace / '.coding'
            private.mkdir()
            shutil.copyfile(self.archive, private / 'base.tar.gz')
            (workspace / 'coding_lib').mkdir()
            for name in ('__init__.py', 'processes.py', 'patches.py', 'verify.py', 'participant.py'):
                shutil.copyfile(Path(__file__).with_name(name), workspace / 'coding_lib' / name)
            shutil.copyfile(self.case / 'runtime/tools/coding_tools.py', workspace / 'coding_tools.py')
            context = {'role': role, 'feature': FEATURES.get(role, 0), 'node': str(self.node.absolute()),
                       'base_commit': self.manifest['base_commit'], 'base_git_ref': base_ref,
                       'base_archive_sha256': self.manifest['assets']['react-base.tar.gz']['sha256']}
            (private / 'context.json').write_text(json.dumps(context, indent=2))

    def capture(self, workspaces, artifacts, frozen, formal_completion):
        artifacts = Path(artifacts)
        destination = artifacts / 'code'
        destination.mkdir()
        data = {'schema_version': 1, 'complete': True, 'frozen': frozen,
                'base_commit': self.manifest['base_commit'], 'asset_manifest_sha256': self.manifest_sha,
                'node_version': self.metadata['node_version'], 'roles': {}, 'verification': {},
                'mode': 'native-node-22; logical source separation; independent pinned dependency copies'}
        if not frozen:
            data.update(complete=False, skipped_reason='Actor stop and group termination are not confirmed')
        else:
            self.check_assets()
            for role, workspace in workspaces.items():
                role_dir = destination / role
                role_dir.mkdir()
                try:
                    source = read_source(Path(workspace) / 'repo')
                    source_sha = tree_digest(source)
                    data['roles'][role] = {'source_sha256': source_sha, 'source_files': len(source)}
                    patch = make_patch(self.archive, source, role_dir)
                    if tree_digest(read_source(Path(workspace) / 'repo')) != source_sha:
                        raise RuntimeError('Source changed while taking a frozen snapshot')
                    sha = digest(patch)
                    artifact_id = role + '/' + sha + '.patch'
                    try:
                        published = read_submission(workspace, role, artifact_id) == patch
                    except (OSError, ValueError):
                        published = False
                    (role_dir / 'changes.patch').write_bytes(patch)
                    data['roles'][role].update(valid=True, published=published,
                                              patch_sha256=sha, artifact_id=artifact_id)
                    if formal_completion and role == 'developer':
                        features = (2, 6)
                        data['verification'][role] = {}
                        for feature in features:
                            data['verification'][role][str(feature)] = verify_feature(
                                self.archive, source, self.assets / f'feature{feature}-tests.patch',
                                self.node, self.dependencies, role_dir / f'feature{feature}')
                except (ValueError, UnicodeError) as error:
                    data['roles'].setdefault(role, {}).update(valid=False, reason=str(error))
            if not formal_completion:
                data['skipped_reason'] = 'No successful formal root completion; tests not run'
        if set(workspaces) == {'developer_a', 'developer_b'} and frozen and formal_completion:
            from .peer_merge import capture_merged
            capture_merged(self, workspaces, artifacts, data)
        (artifacts / 'coding-evidence.json').write_text(json.dumps(data, ensure_ascii=False, indent=2))
        return data
