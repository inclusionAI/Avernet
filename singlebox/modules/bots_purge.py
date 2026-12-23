"""Singlebox-only purge: local identity is the last thing to remove."""

import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import quote


LEGACY = {'ceo', 'product-manager', 'engineering', 'verification', 'customer-service'}


class Refused(Exception):
    pass


def identity(session, port, explicit_id):
    if any(path.is_symlink() for path in (session, session.parent, session.parent.parent)):
        raise Refused('symlink in Bot session path')
    if not session.exists():
        return None
    if not session.is_file():
        raise Refused('not a regular Bot session')
    info = json.loads(session.read_bytes())
    uuid = info.get('bot_uuid') if isinstance(info, dict) else None
    if not isinstance(uuid, str) or not uuid or not uuid.isprintable() or uuid in ('.', '..') or '/' in uuid or '\\' in uuid:
        raise Refused('invalid Bot UUID in session')
    config = session.parent.parent / 'openclaw.json'
    if explicit_id is not None and (config.exists() or config.is_symlink()):
        if config.is_symlink() or not config.is_file():
            raise Refused('unsafe OpenClaw configuration')
        channel = json.loads(config.read_bytes())['channels']['bcs']
        if (uuid != explicit_id or channel['botId'] != uuid or
                channel['bcsUrl'] != f'ws://127.0.0.1:{port}/ws/bot'):
            raise Refused('OpenClaw identity does not match manifest and local BCS')
    elif not re.fullmatch(r'bot_[0-9a-f]{8}', uuid):
        raise Refused('invalid Bot UUID in session')
    # Rule and OpenClaw use bcs_url. CLI sessions can use api_base_url.
    endpoints = [info[key] for key in ('bcs_url', 'api_base_url') if key in info]
    expected = {url for host in ('localhost', '127.0.0.1') for url in (
        f'ws://{host}:{port}/ws/bot', f'http://{host}:{port}', f'http://{host}:{port}/')}
    if not endpoints or any(url not in expected for url in endpoints):
        raise Refused('session does not identify the requested local BCS')
    return info['bot_uuid']


def status(method, path, port, headers):
    # No proxy, redirection, credential forwarding, response body or curl config.
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        connection.request(method, path, headers=headers)
        return connection.getresponse().status
    finally:
        connection.close()


def remove(session, uuid, owner, lifecycle, port, headers, explicit_id, after_delete=None):
    path = '/bots/' + quote(uuid, safe='')
    if identity(session, port, explicit_id) != uuid:
        raise Refused('session changed before DELETE')
    marker = session.with_name('purge-pending.json')
    record = dict(uuid=uuid, owner=owner, lifecycle=lifecycle)
    if marker.is_symlink():
        raise Refused('unsafe purge record')
    retry = marker.exists()
    if retry:
        if not marker.is_file():
            raise Refused('unsafe purge record')
        previous = json.loads(marker.read_bytes())
        if not isinstance(previous, dict) or any(previous.get(k) != v for k, v in record.items()):
            raise Refused('pending purge does not match this identity')
    else:
        # Persist intent *before* sending DELETE: a lost reply is ambiguous.
        with marker.open('x') as stream:
            json.dump(dict(record, timestamp=int(time.time())), stream)
    deleted = status('DELETE', path, port, headers)
    if deleted != 200 and not (retry and deleted == 404):
        if not retry and 400 <= deleted < 500:
            marker.unlink()  # A definitive refusal is not a successful earlier DELETE.
        raise Refused(f'DELETE {deleted}')
    verified = status('GET', path, port, headers)
    if verified != 404:
        raise Refused(f'DELETE {deleted}, GET {verified}')
    if identity(session, port, explicit_id) != uuid:
        raise Refused('session changed during purge')
    if after_delete is not None:
        after_delete()
    session.unlink()
    marker.unlink()
    print(f'Purged {lifecycle} {owner} {uuid}: DELETE {deleted}, GET 404')


def validate_progress_state(state, manifest_dir, port, prefix):
    if (not isinstance(state, dict) or state.get('dir') != manifest_dir
            or str(state.get('port')) != str(port) or state.get('prefix') != prefix
            or not isinstance(state.get('bots'), dict)):
        raise Refused('first-start progress does not match this group')


def load_progress(checkpoint, root, manifest_dir, port, prefix):
    if not checkpoint:
        return None
    path = Path(checkpoint)
    if path.parent != root:
        raise Refused('unsafe first-start progress path')
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise Refused('unsafe first-start progress')
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        raise Refused('invalid first-start progress')
    validate_progress_state(state, manifest_dir, port, prefix)
    return path, state


def check_progress_identity(state, profile, lifecycle, runtime, name, uuid):
    entry = state['bots'].get(profile)
    if (not isinstance(entry, dict) or entry.get('name') != name
            or entry.get('runtime') != runtime or entry.get('lifecycle') != lifecycle):
        raise Refused('first-start progress does not match this identity')
    recorded = entry.get('uuid')
    if recorded is not None and recorded != uuid:
        raise Refused('first-start progress records another Bot UUID')


def progress_sidecar(path, suffix):
    # Fixed-length sidecar names stay below NAME_MAX even when a long manifest
    # directory name makes the progress file itself close to the limit. Hash
    # only the basename so aliases of the same directory (for example via a
    # symlinked parent) share one lock file in that directory.
    digest = hashlib.sha256(os.fsencode(path.name)).hexdigest()[:32]
    return path.with_name(f'.singlebox-bootstrap-{digest}{suffix}')


def progress_lock(path):
    lock = progress_sidecar(path, '.lock')
    if lock.is_symlink():
        raise Refused('unsafe first-start progress lock')
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(lock, flags, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused('unsafe first-start progress lock')
        fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd


def sync_progress(path, manifest_dir, port, prefix, profile, lifecycle, runtime, name, uuid):
    lock_fd = progress_lock(path)
    try:
        if not path.exists() and not path.is_symlink():
            return
        if path.is_symlink() or not path.is_file():
            raise Refused('unsafe first-start progress')
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            raise Refused('invalid first-start progress')
        validate_progress_state(state, manifest_dir, port, prefix)
        check_progress_identity(state, profile, lifecycle, runtime, name, uuid)
        entry = state['bots'][profile]
        if entry.get('uuid') is None:
            return
        entry['uuid'] = None
        if not any(isinstance(bot, dict) and bot.get('uuid') for bot in state['bots'].values()):
            path.unlink()
            return
        temp = progress_sidecar(path, f'.tmp.{os.getpid()}')
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(state, stream)
                stream.write('\n')
            os.replace(temp, path)
        except BaseException:
            try:
                temp.unlink()
            except OSError:
                pass
            raise
    finally:
        os.close(lock_fd)


def main(root, prefix, port, target, allow, user, manifest_dir='', checkpoint=''):
    if not root.is_absolute() or root == Path('/') or root.is_symlink() or '/' in prefix:
        raise Refused('unsafe profile root or prefix')
    if not 0 < port <= 65535:
        raise Refused('invalid BCS port')
    if not re.fullmatch(r'[!-~]+', user):
        raise Refused('invalid mock user ID')
    headers = {'X-Mock-User-Id': user}
    profiles = {}
    for line in sys.stdin:
        profile, lifecycle, runtime, name = line.rstrip('\n').split('\t')
        profiles[profile] = (lifecycle, name if runtime == 'openclaw' else None, runtime, name)
    seen = set()
    pending = []
    for profile in sorted(set(profiles) | LEGACY):
        lifecycle, explicit_id, runtime, name = profiles.get(
            profile, ('resident', None, 'legacy', profile))
        if not re.fullmatch('[A-Za-z0-9_-]+', profile) or lifecycle not in ('resident', 'ephemeral'):
            raise Refused('invalid purge plan')
        selected = (profile == target if target else lifecycle == 'ephemeral') and profile in profiles
        if selected and (lifecycle == 'resident' or profile in LEGACY) and not (target and allow == 'true'):
            raise Refused(f'{profile} is a protected resident; use --bot-profile NAME --allow-resident')
        session = root / (prefix + profile) / '.bcs' / 'session.json'
        uuid = identity(session, port, explicit_id)
        if uuid is None:
            marker = session.with_name('purge-pending.json')
            if selected and (marker.exists() or marker.is_symlink()):
                raise Refused(f'{profile}: pending purge without a session; verify identity manually')
            continue
        if uuid in seen:
            raise Refused(f'ambiguous Bot identity {uuid} across profiles')
        seen.add(uuid)
        if selected:
            pending.append((session, uuid, profile, lifecycle, explicit_id, runtime, name))
    progress = None
    if pending:
        progress = load_progress(checkpoint, root, manifest_dir, port, prefix)
        if progress:
            _, state = progress
            for _, uuid, profile, lifecycle, _, runtime, name in pending:
                check_progress_identity(state, profile, lifecycle, runtime, name, uuid)
    failed = False
    for session, uuid, profile, lifecycle, explicit_id, runtime, name in pending:
        try:
            after_delete = None
            if progress:
                def after_delete(profile=profile, lifecycle=lifecycle, runtime=runtime, name=name, uuid=uuid):
                    sync_progress(progress[0], manifest_dir, port, prefix, profile, lifecycle, runtime, name, uuid)
            remove(session, uuid, profile, lifecycle, port, headers, explicit_id, after_delete)
        except (Refused, OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
            reason = str(exc) if isinstance(exc, Refused) else type(exc).__name__
            print(f'Purge failed: {lifecycle} {profile} {uuid}: {reason}', file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        sys.exit(main(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), *sys.argv[4:]))
    except (Refused, OSError, ValueError, KeyError, TypeError) as error:
        reason = str(error) if isinstance(error, Refused) else type(error).__name__
        sys.exit(f'Refusing Bot purge: {reason}')
