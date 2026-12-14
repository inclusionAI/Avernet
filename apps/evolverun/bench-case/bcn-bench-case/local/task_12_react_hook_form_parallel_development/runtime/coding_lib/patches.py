"""Local source exports. Reconstruction never uses actor Git metadata."""
import hashlib
from pathlib import Path, PurePosixPath
import re
import tarfile
import tempfile

from .processes import git, init_git

ROLES = ('developer', 'developer_a', 'developer_b')
SOURCE = r'src/(?!.*(?:__tests__|__typetest__|__mocks__)/)(?!.*\.(?:test|spec)(?:-d)?\.tsx?$)(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+\.tsx?'
MAX_PATCH = 512 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def extract_base(archive, target):
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, 'r:gz') as handle:
        members = handle.getmembers()
        if not members or len(members) > 3000 or sum(m.size for m in members) > 30_000_000:
            raise ValueError('Unexpected baseline archive size')
        prefix = PurePosixPath(members[0].name).parts[0]
        for member in members:
            path = PurePosixPath(member.name)
            if (path.is_absolute() or '..' in path.parts or path.parts[0] != prefix
                    or not (member.isfile() or member.isdir())):
                raise ValueError('Unsafe baseline archive member')
            relative = Path(*path.parts[1:])
            if not relative.parts:
                continue
            output = target / relative
            if member.isdir():
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(handle.extractfile(member).read())
                output.chmod(0o755 if member.mode & 0o111 else 0o644)
    return target


def read_source(project):
    project = Path(project)
    root = project / 'src'
    if not root.is_dir() or root.is_symlink() or project.is_symlink():
        raise ValueError('Missing ordinary React Hook Form source directory')
    result = {}
    for path in root.rglob('*'):
        if path.is_symlink():
            raise ValueError('Source symlinks are not permitted')
        if not path.is_file() or path.suffix not in ('.ts', '.tsx'):
            continue
        name = path.relative_to(project).as_posix()
        if not re.fullmatch(SOURCE, name):
            continue
        data = path.read_bytes()
        if len(data) > 1_000_000:
            raise ValueError('Source file too large')
        data.decode('utf-8')
        result[name] = data
    if not result or len(result) > 128 or sum(map(len, result.values())) > 8_000_000:
        raise ValueError('Unexpected source tree size')
    return result


def tree_digest(source):
    value = hashlib.sha256()
    for name, data in sorted(source.items()):
        encoded = name.encode()
        value.update(len(encoded).to_bytes(8, 'big')); value.update(encoded)
        value.update(len(data).to_bytes(8, 'big')); value.update(data)
    return value.hexdigest()


def overlay_source(project, source):
    project = Path(project)
    for path in (project / 'src').rglob('*'):
        if path.is_file() and re.fullmatch(SOURCE, path.relative_to(project).as_posix()) and path.relative_to(project).as_posix() not in source:
            path.unlink()
    for name, data in source.items():
        if not re.fullmatch(SOURCE, name):
            raise ValueError('Disallowed source path')
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o644)


def make_patch(archive, source, scratch):
    with tempfile.TemporaryDirectory(dir=scratch, prefix='patch-') as directory:
        project = extract_base(archive, Path(directory) / 'repo')
        init_git(project)
        overlay_source(project, source)
        git(project, 'add', '--all', 'src')
        patch = git(project, 'diff', '--cached', '--no-ext-diff', '--no-textconv',
                    '--no-renames', '--full-index', '--binary', 'HEAD', '--', 'src').encode()
    validate_patch(patch)
    return patch


def validate_patch(patch):
    if not patch or len(patch) > MAX_PATCH:
        raise ValueError('Patch must be nonempty and bounded')
    text = patch.decode('utf-8')
    headers = [line for line in text.splitlines() if line.startswith('diff --git ')]
    if not headers or 'GIT binary patch' in text.splitlines():
        raise ValueError('Expected a text source patch')
    for header in headers:
        match = re.fullmatch(r'diff --git a/(' + SOURCE + r') b/(' + SOURCE + r')', header)
        if not match or match[1] != match[2]:
            raise ValueError('Patch path is outside production TypeScript sources')
    in_hunk = False
    for line in text.splitlines():
        if line.startswith('diff --git '):
            in_hunk = False
        elif line.startswith('@@ '):
            in_hunk = True
        if in_hunk:
            continue
        if line.startswith(('new file mode ', 'old mode ', 'new mode ', 'deleted file mode ')):
            if line.split()[-1] != '100644':
                raise ValueError('Only regular TypeScript files are allowed')
        if line.startswith(('--- ', '+++ ')):
            path = line[4:]
            if path != '/dev/null' and not re.fullmatch('[ab]/' + SOURCE, path):
                raise ValueError('Disallowed patch file header')


def artifact_parts(artifact_id):
    match = re.fullmatch(r'(developer|developer_a|developer_b)/([a-f0-9]{64})\.patch', artifact_id)
    if not match:
        raise ValueError('Invalid artifact id')
    return match[1], match[2]


def publish(exchange, role, patch):
    if role not in ROLES:
        raise ValueError('Unknown role')
    validate_patch(patch)
    sha = digest(patch)
    folder = Path(exchange) / role
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (sha + '.patch')
    if path.exists():
        if path.is_symlink() or path.read_bytes() != patch:
            raise ValueError('Artifact content changed')
    else:
        with path.open('xb') as handle:
            handle.write(patch)
    return {'artifact_id': role + '/' + path.name, 'sha256': sha}
