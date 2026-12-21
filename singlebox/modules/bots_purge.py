"""Singlebox-only purge: local identity is the last thing to remove."""

import http.client
import json
import os
from pathlib import Path
import re
import sys
import time


LEGACY = {'ceo', 'product-manager', 'engineering', 'verification', 'customer-service'}


class Refused(Exception):
    pass


def identity(session, port):
    if any(path.is_symlink() for path in (session, session.parent, session.parent.parent)):
        raise Refused('symlink in Bot session path')
    if not session.exists():
        return None
    if not session.is_file():
        raise Refused('not a regular Bot session')
    info = json.loads(session.read_bytes())
    if not isinstance(info, dict) or not re.fullmatch(r'bot_[0-9a-f]{8}', str(info.get('bot_uuid'))):
        raise Refused('invalid Bot UUID in session')
    # Rule and OpenClaw use bcs_url. CLI sessions can use api_base_url.
    endpoints = [info[key] for key in ('bcs_url', 'api_base_url') if key in info]
    expected = {url for host in ('localhost', '127.0.0.1') for url in (
        f'ws://{host}:{port}/ws/bot', f'http://{host}:{port}', f'http://{host}:{port}/')}
    if not endpoints or any(url not in expected for url in endpoints):
        raise Refused('session does not identify the requested local BCS')
    return info['bot_uuid']


def status(method, uuid, port, headers):
    # No proxy, redirection, credential forwarding, response body or curl config.
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
    try:
        connection.request(method, '/bots/' + uuid, headers=headers)
        return connection.getresponse().status
    finally:
        connection.close()


def remove(session, uuid, owner, lifecycle, port, headers):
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
    if identity(session, port) != uuid:
        raise Refused('session changed before DELETE')
    deleted = status('DELETE', uuid, port, headers)
    if deleted != 200 and not (retry and deleted == 404):
        if not retry and 400 <= deleted < 500:
            marker.unlink()  # A definitive refusal is not a successful earlier DELETE.
        raise Refused(f'DELETE {deleted}')
    verified = status('GET', uuid, port, headers)
    if verified != 404:
        raise Refused(f'DELETE {deleted}, GET {verified}')
    if identity(session, port) != uuid:
        raise Refused('session changed during purge')
    session.unlink()
    marker.unlink()
    print(f'Purged {lifecycle} {owner} {uuid}: DELETE {deleted}, GET 404')


def main(root, prefix, port, target, allow, user, nickname):
    if not root.is_absolute() or root == Path('/') or root.is_symlink() or '/' in prefix:
        raise Refused('unsafe profile root or prefix')
    if not 0 < port <= 65535:
        raise Refused('invalid BCS port')
    profiles = dict(line.rstrip('\n').split('\t') for line in sys.stdin)
    headers = {'X-Mock-User-Id': user, 'X-Mock-Nick-Name': nickname}
    seen = set()
    pending = []
    for profile in sorted(set(profiles) | LEGACY):
        lifecycle = profiles.get(profile, 'resident')
        if not re.fullmatch('[A-Za-z0-9_-]+', profile) or lifecycle not in ('resident', 'ephemeral'):
            raise Refused('invalid purge plan')
        selected = (profile == target if target else lifecycle == 'ephemeral') and profile in profiles
        if selected and (lifecycle == 'resident' or profile in LEGACY) and not (target and allow == 'true'):
            raise Refused(f'{profile} is a protected resident; use --bot-profile NAME --allow-resident')
        session = root / (prefix + profile) / '.bcs' / 'session.json'
        uuid = identity(session, port)
        if uuid is None:
            marker = session.with_name('purge-pending.json')
            if selected and (marker.exists() or marker.is_symlink()):
                raise Refused(f'{profile}: pending purge without a session; verify identity manually')
            continue
        if uuid in seen:
            raise Refused(f'ambiguous Bot identity {uuid} across profiles')
        seen.add(uuid)
        if selected:
            pending.append((session, uuid, profile, lifecycle))
    failed = False
    for session, uuid, profile, lifecycle in pending:
        try:
            remove(session, uuid, profile, lifecycle, port, headers)
        except (Refused, OSError, ValueError, http.client.HTTPException) as exc:
            reason = str(exc) if isinstance(exc, Refused) else type(exc).__name__
            print(f'Purge failed: {lifecycle} {profile} {uuid}: {reason}', file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        sys.exit(main(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), *sys.argv[4:]))
    except (Refused, OSError, ValueError, TypeError) as error:
        reason = str(error) if isinstance(error, Refused) else type(error).__name__
        sys.exit(f'Refusing Bot purge: {reason}')
