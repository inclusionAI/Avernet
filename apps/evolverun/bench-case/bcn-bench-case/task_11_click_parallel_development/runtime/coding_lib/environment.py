"""Case-owned workspace preparation and verification after the Runtime freezes actors."""
import json
from pathlib import Path
import shutil

from .patches import digest, extract_base, make_patch, read_source, tree_digest
from .processes import execute, init_git
from .submissions import read_submission
from .verify import verify_feature

FEATURES = {'developer_a': 1, 'developer_b': 4}


class CodeEnvironment:
    def __init__(self, case, environment, run_dir):
        self.case, self.directory, self.run_dir = Path(case), Path(environment), Path(run_dir)
        self.manifest_bytes = (self.case / 'source/asset-manifest.json').read_bytes()
        self.manifest = json.loads(self.manifest_bytes)
        self.manifest_sha = digest(self.manifest_bytes)
        self.metadata = json.loads((self.directory / 'environment.json').read_text())
        self.assets = self.directory / 'assets'
        self.archive = self.assets / 'click-base.tar.gz'
        self.python = Path(self.metadata['python'])

    def preflight(self):
        if (self.metadata.get('schema_version') != 1
                or self.metadata.get('asset_manifest_sha256') != self.manifest_sha
                or self.metadata.get('baseline', {}).get('passed') is not True):
            raise ValueError('Prepare this case environment before running')
        self.check_assets()
        probe = execute([self.python, '-I', '-c', 'import sys; print(".".join(map(str,sys.version_info[:3])))'], self.directory)
        if probe['returncode'] or probe['output'].strip() != self.manifest['python_version']:
            raise ValueError('Prepared Python version changed')

    def check_assets(self):
        for name, item in self.manifest['assets'].items():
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
            private = workspace / '.coding'
            private.mkdir()
            shutil.copyfile(self.archive, private / 'base.tar.gz')
            (workspace / 'coding_lib').mkdir()
            for name in ('__init__.py', 'processes.py', 'patches.py', 'verify.py', 'participant.py'):
                shutil.copyfile(Path(__file__).with_name(name), workspace / 'coding_lib' / name)
            shutil.copyfile(self.case / 'runtime/tools/coding_tools.py', workspace / 'coding_tools.py')
            context = {'role': role, 'feature': FEATURES.get(role, 0),
                       'python': str(self.python.absolute()), 'base_commit': self.manifest['base_commit'],
                       'base_git_ref': base_ref,
                       'base_archive_sha256': self.manifest['assets']['click-base.tar.gz']['sha256']}
            (private / 'context.json').write_text(json.dumps(context, indent=2))

    def capture(self, workspaces, artifacts, frozen, formal_completion):
        artifacts = Path(artifacts)
        destination = artifacts / 'code'
        destination.mkdir()
        data = {'schema_version': 1, 'complete': True, 'frozen': frozen,
                'base_commit': self.manifest['base_commit'], 'asset_manifest_sha256': self.manifest_sha,
                'python_version': self.metadata['python_version'], 'roles': {},
                'verification': {}, 'mode': 'native-python-3.11; logical filesystem separation'}
        if not frozen:
            data.update(complete=False, skipped_reason='Actor stop and group termination are not confirmed')
        else:
            self.check_assets()
            for role, workspace in workspaces.items():
                role_dir = destination / role
                role_dir.mkdir()
                try:
                    source = read_source(Path(workspace) / 'repo')
                    patch = make_patch(self.archive, source, role_dir)
                    if tree_digest(read_source(Path(workspace) / 'repo')) != tree_digest(source):
                        raise RuntimeError('Source changed while taking a frozen snapshot')
                    sha = digest(patch)
                    artifact_id = role + '/' + sha + '.patch'
                    try:
                        published = read_submission(workspace, role, artifact_id) == patch
                    except (OSError, ValueError):
                        published = False
                    (role_dir / 'changes.patch').write_bytes(patch)
                    info = {'valid': True, 'published': published, 'patch_sha256': sha,
                            'artifact_id': artifact_id, 'source_sha256': tree_digest(source),
                            'source_files': len(source)}
                    data['roles'][role] = info
                    if formal_completion and role == 'developer':
                        features = (1, 4)
                        data['verification'][role] = {}
                        for feature in features:
                            data['verification'][role][str(feature)] = verify_feature(
                                self.archive, source, self.assets / f'feature{feature}-tests.patch',
                                self.python, role_dir / f'feature{feature}')
                except (ValueError, UnicodeError) as error:
                    data['roles'][role] = {'valid': False, 'reason': str(error)}
            if not formal_completion:
                data['skipped_reason'] = 'No successful formal root completion; tests not run'
        if set(workspaces) == {'developer_a', 'developer_b'} and frozen and formal_completion:
            from .peer_merge import capture_merged
            capture_merged(self, workspaces, artifacts, data)
        (artifacts / 'coding-evidence.json').write_text(json.dumps(data, ensure_ascii=False, indent=2))
        return data
