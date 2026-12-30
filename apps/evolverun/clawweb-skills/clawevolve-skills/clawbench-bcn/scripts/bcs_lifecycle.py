"""BCN Bench writes. The Driver submits, only the local Runner cleans up."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote, urlsplit


def _connection(env, endpoint=None):
    # Same Bot credential sources as bcs-cli. Never adopt another Bot's token
    # in parent-auth mode, or silently downgrade an office gateway to Bearer.
    if env.get('BCN_AUTH_MODE') == 'agentpass-subbots':
        raise RuntimeError('Parent authorization is not available in Bench')
    session = {}
    # Clap resolves MOLTIS_BCS_URL as --url before consulting BCS_API_BASE_URL.
    if endpoint is None:
        endpoint = env.get('MOLTIS_BCS_URL', env.get('BCS_API_BASE_URL'))
    if env.get('BOT_DATA_DIR') and (not env.get('BCN_BOT_TOKEN') or endpoint is None):
        path = Path(env['BOT_DATA_DIR']) / '.bcs/session.json'
        if path.is_file():
            session = json.loads(path.read_text(encoding='utf-8'))
    token = env.get('BCN_BOT_TOKEN') or session.get('token')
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

    # 以下为安全注释COSEC
    # Endpoint comes only from the trusted runtime, never the Case or output.
    # Direct connection, no redirects and no credentials in errors.
    if endpoint is None:
        endpoint = session.get('api_base_url') or session.get('bcs_url')
    if not isinstance(endpoint, str):
        raise ValueError('Missing BCS endpoint')
    url = urlsplit(endpoint.strip())
    if url.scheme not in ('ws', 'wss', 'http', 'https') or not url.hostname or url.username is not None:
        raise ValueError('Invalid BCS endpoint')
    local = url.hostname in ('localhost', '127.0.0.1', '::1')
    if not local and env.get('tc_sdb_nenv', 'production') != 'production':
        raise RuntimeError('Office gateway authentication is not available in Bench')
    cls = http.client.HTTPSConnection if url.scheme in ('https', 'wss') else http.client.HTTPConnection
    return cls(url.hostname, url.port, timeout=30), url.path.removesuffix('/ws/bot').rstrip('/'), headers


def _post(env, route, payload=None, endpoint=None):
    conn, prefix, headers = _connection(env, endpoint)
    body = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    try:
        conn.request('POST', prefix + route, body, headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise RuntimeError(f'BCS HTTP {response.status}')
        return json.load(response)
    finally:
        conn.close()


def terminate_group(client, gid):
    """Only called with the local create-group receipt and original CLI environment."""
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', gid) or urlsplit(client.url).hostname != '127.0.0.1':
        raise ValueError('Invalid local Bench group or endpoint')
    return _post(client.env, f'/groups/{gid}/terminate', endpoint=client.url)


def complete(sid, output=None, error=None, capture=None):
    marker = Path(__file__).with_name('root-session')
    if capture is None:
        bound = marker.read_text().strip()
    else:
        if marker.exists():
            raise ValueError('A local Driver cannot override its bound Session')
        data = json.loads(capture.read_text(encoding='utf-8'))
        if (data.get('strategy') != 'peer-to-peer' or data.get('finished_at')
                or not sid.startswith(data['group_id'] + ':')):
            raise ValueError('Expected an active peer Bench capture')
        bound = data['session_id']
    if not sid or sid != bound:
        raise ValueError('Not the current Bench root Session')
    payload = {}
    if output is not None:
        raw = Path(output[1:]).read_text(encoding='utf-8') if output.startswith('@') else output
        payload['output'] = json.loads(raw)
    if error is not None:
        payload['error'] = error
    return _post(os.environ, '/sessions/' + quote(sid, safe='') + '/complete', payload)


def main():
    parser = argparse.ArgumentParser(description='Submit the current peer Bench Session as its Driver')
    parser.add_argument('command', choices=['session'])
    parser.add_argument('action', choices=['complete'])
    parser.add_argument('sid')
    parser.add_argument('--output')
    parser.add_argument('--error')
    parser.add_argument('--capture', type=Path, help='Inhouse active run capture.json')
    args = parser.parse_args()
    try:
        receipt = complete(args.sid, args.output, args.error, args.capture)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, http.client.HTTPException) as exc:
        print('BCS submission failed:', str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
              file=sys.stderr)
        return 1
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
