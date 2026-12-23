"""Plan a local Singlebox reset. Never call BCS or recursively remove a tree."""

import os
from pathlib import Path
import stat
import subprocess
import sys

from bots_purge import Refused, identity


def present(path, directory=False):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if directory:
        if not stat.S_ISDIR(mode) or not os.access(path, os.R_OK | os.X_OK):
            raise Refused(f'unsafe or unreadable directory: {path}')
    elif not stat.S_ISREG(mode) or not os.access(path.parent, os.W_OK | os.X_OK):
        raise Refused(f'unsafe or non-removable file: {path}')
    return True


def root(value):
    path = Path(value)
    if (not path.is_absolute() or '..' in path.parts or path.resolve() in (Path('/'), Path.home().resolve())
            or path.is_symlink()):
        raise Refused(f'unsafe standalone root: {path}')
    present(path, directory=True)
    return path


def sessions(profiles, port, selected, checkpoint):
    if not present(profiles, directory=True):
        return []
    files = []
    for profile in profiles.iterdir():
        if profile.is_symlink():
            raise Refused(f'linked profile: {profile}')
        if profile.name.startswith('.singlebox-bootstrap-') and profile.name.endswith('.json'):
            if str(profile) != checkpoint or not present(profile):
                raise Refused('first-start progress found; use clean bcs_bots with the matching --profile-dir')
            files.append(profile)
        if not profile.is_dir():
            continue
        directory = profile / '.bcs'
        if not present(directory, directory=True):
            continue
        if present(directory / 'purge-pending.json'):
            raise Refused('pending purge; finish the purge before resetting BCS')
        session = directory / 'session.json'
        if not present(session):
            continue
        if profile.name not in selected:
            raise Refused(f'unselected session: {profile.name}; use clean bcs_bots with the matching group')
        if not identity(session, port, selected[profile.name]):
            raise Refused('missing local identity')
        files.append(session)
    return files


def baas_sessions(directory):
    if not present(directory, directory=True):
        return []
    found = []

    def fail(error):
        raise Refused(f'unsafe or unreadable BaaS session directory: {error.filename or directory}')

    for current, dirs, files in os.walk(directory, followlinks=False, onerror=fail):
        current_path = Path(current)
        for name in dirs:
            if name == '.bcs' and (current_path / name).is_symlink():
                raise Refused(f'linked BaaS session directory: {current_path / name}')
        if current_path.name == '.bcs':
            dirs[:] = []
            session = current_path / 'session.json'
            if (session.exists() or session.is_symlink()) and present(session):
                found.append(session)
    return found


def main(action, runtime, openclaw, port, checkpoint, baas_root, baas_backup_root=''):
    runtime = root(runtime)
    profiles = root(openclaw) / 'profiles'
    selected = {}
    for line in sys.stdin:
        profile, kind, name = line.rstrip('\n').split('\t')
        selected[profile] = name if kind == 'openclaw' else None
    local = sessions(profiles, port, selected, checkpoint)
    baas = baas_sessions(Path(baas_root)) if baas_root else []
    if baas_backup_root:
        baas += baas_sessions(Path(baas_backup_root))
    if baas:
        raise Refused(f'BaaS-managed Bot session found: {baas[0]}; resetting BCS would strand it')
    data, config = runtime / 'bcs_data', runtime / 'bcs-config'
    for directory in data, config:
        present(directory, directory=True)
    database = [data / name for name in ('bcs.db', 'bcs.db-wal', 'bcs.db-shm', 'bcs.db-journal')
                if present(data / name)]
    generated = [config / name for name in ('bcs-config.toml', 'bcs-config-local.toml',
                                           'catalog-labels.toml', 'agent-card-template-local.toml')
                 if present(config / name)]
    if action != 'apply':
        return
    if database:
        check = subprocess.run(['lsof', '-t', '--', *database], capture_output=True)
        if check.returncode != 1 or check.stdout or check.stderr:
            raise Refused('cannot confirm SQLite files are closed; check other BCS instances')
    # All checks precede the first unlink. Never remove a session if removing
    # the database failed. Missing files on a retry are already clean.
    for path in generated + database + local:
        path.unlink()


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except Refused as error:
        sys.exit(f'Refusing local BCS reset: {error}')
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        sys.exit(f'Local BCS reset failed: {type(error).__name__}')
