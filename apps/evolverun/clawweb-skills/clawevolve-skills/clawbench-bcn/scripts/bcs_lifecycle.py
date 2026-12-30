"""Terminate a temporary Local Bench group using the original Bot identity."""
import http.client
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


def terminate_group(client, gid):
    url = urlsplit(client.url)
    if (not re.fullmatch(r'[a-zA-Z0-9_-]+', gid) or url.scheme != 'http'
            or url.hostname != '127.0.0.1' or url.username is not None or url.path not in ('', '/')
            or url.query or url.fragment):
        raise ValueError('Invalid local Bench group or endpoint')
    env = client.env
    if env.get('BCN_AUTH_MODE') == 'agentpass-subbots':
        raise RuntimeError('Parent authorization is not available in Bench')
    token = env.get('BCN_BOT_TOKEN')
    if not token and env.get('BOT_DATA_DIR'):
        path = Path(env['BOT_DATA_DIR']) / '.bcs/session.json'
        token = json.loads(path.read_text(encoding='utf-8')).get('token')
    if not isinstance(token, str) or not token:
        raise RuntimeError('Missing BCS Bot identity')
    headers = {'Authorization': 'Bearer ' + token}
    if 'BCN_ACTOR_BOT_ID' in env:
        actor = env['BCN_ACTOR_BOT_ID']
        if not re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,256}', actor):
            raise ValueError('Invalid Bot actor')
        headers['X-BCN-Actor-Bot-Id'] = actor
    if env.get('BCS_COOKIE'):
        headers['Cookie'] = env['BCS_COOKIE']

    # Only the configured loopback service, no redirects or credential logging.
    conn = http.client.HTTPConnection('127.0.0.1', url.port, timeout=30)
    try:
        conn.request('POST', f'/groups/{gid}/terminate', headers=headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise RuntimeError(f'BCS HTTP {response.status}')
        receipt = json.load(response)
    finally:
        conn.close()
    if (not isinstance(receipt, dict) or receipt.get('terminated') is not True
            or receipt.get('group_id') != gid or receipt.get('status') != 'completed'):
        raise RuntimeError('BCS did not confirm termination of this group')
