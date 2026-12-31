#!/usr/bin/env python3
"""Black-box channel -> real BCS queue -> HTTP provider caller contract.

Starts an isolated test-utils executable with its own SQLite store and ports.
No core calls, database mutation, production ingress or BaaS dependencies.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import queue
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
from urllib.parse import urlencode
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from caller_identity_story import WorkbenchSocket, segment
from collaboration.definition_validation import check_definitions
from groups.create_validation import check_group_create_contracts
from group_session_ws_probe import _gateway_principal_token
from local_principal_env import isolated_principal_env  # noqa: E402


TRACE_QUERY_MARKER = 'redact-this-value'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.traces.put((self.path, self.headers.get('X-E2E-Trace-Id'), self.headers.get('X-E2E-Span-Id')))
        # Group setup may emit unrelated welcome/inject messages. Track only
        # this story's user sends, including any invalid sends that leak through.
        if 'caller-e2e-message' in json.dumps(body.get('message', {})):
            self.server.received.put((body, self.headers.get('Authorization'), self.headers.get('X-E2E-Caller')))
        if body.get('method') == 'caller.container.ensure':
            payload = json.dumps({'ok': True, 'isolation': {
                'level': 'container_bound', 'binding_ref': body['id'],
                'expires_at_ms': int(time.time() * 1000) + 600_000}}).encode()
            content_type = 'application/json'
        elif self.path == '/sse':
            payload = ('event: chat\ndata: ' + json.dumps({'runId': body['id'], 'seq': 1,
                'state': 'final', 'message': {'role': 'assistant',
                'content': [{'type': 'text', 'text': 'done'}]}}) + '\n\n').encode()
            content_type = 'text/event-stream'
        else:
            payload, content_type = b'{"ok":true}', 'application/json'
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class Story:
    def __init__(self, base, key, provider, environment='local', credential_type='iam-token'):
        self.base, self.key, self.provider = base, key, provider
        self.environment = environment
        self.credential_type = credential_type
        self.delivered = []
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.checks = 0

    def request(self, method, path, body=None, status=200, headers=None):
        if body is None and method in ('POST', 'PUT', 'PATCH'):
            body = {}
        hdr = {'Content-Type': 'application/json', 'X-Mock-User-Id': 'callere2eowner',
               'X-E2E-Trace-Id': 'caller-network-e2e'}
        hdr.update(headers or {})
        req = urllib.request.Request(self.base + path, method=method, headers=hdr,
            data=None if body is None else json.dumps(body).encode())
        try:
            result = self.http.open(req, timeout=20)
        except urllib.error.HTTPError as error:
            result = error
        with result:
            code, raw = result.code, result.read()
        expected = (status,) if isinstance(status, int) else status
        assert code in expected, f'{method} {path}: expected {status}, got {code}'
        self.checks += 1
        return json.loads(raw) if raw else {}

    def callback(self, account, sender='usera', credential='test-token', kind='1', status=200, **overrides):
        body = {'account': account, 'conversation': 'conv-' + account, 'conversation_type': kind,
            'sender': sender, 'message_id': uuid.uuid4().hex, 'text': 'caller-e2e-message', 'credential': credential}
        body.update(overrides)
        self.request('POST', '/channels/caller-e2e/callback', body, status,
            {'X-E2E-Ingress-Key': self.key})
        return body

    def binding(self, bot, mode='caller', status=200, target=None, group_chat_scope=None):
        account = uuid.uuid4().hex
        result = self.request('POST', '/channels/bindings', {
            'channel_type': 'caller-e2e', 'account_ref': account,
            'target': target or {'bot': {'bot_id': bot}}, 'outbound_visibility': 'full_transcript',
            'group_chat_scope': group_chat_scope,
            'env': self.environment, 'config': {'execution_mode': mode}}, status)
        return account, result

    def policy(self, paused):
        current = self.request('GET', '/admin/message-delivery/policy')
        policy = copy.deepcopy(current['policy'])
        policy['flow_enabled'].update(group=True, system=True)
        policy['defaults'].update(mode='enforce', min_send_interval_ms=1, max_running=8)
        policy['pause_dispatch'] = paused
        self.request('PUT', '/admin/message-delivery/policy',
            {'expected_version': current['version'], 'policy': policy})

    def receive(self):
        body, auth, caller_header = self.provider.received.get(timeout=30)
        assert auth == 'Bearer ' + self.registration['bcs_to_provider_token'], 'provider auth changed'
        credential = (body.get('extensions') or {}).get('caller_execution_token')
        expected_header = credential['token'] if self.environment == 'pre' and credential else None
        assert caller_header == expected_header, 'deployment caller header differs from JSON token or leaked into default mode'
        self.delivered.append(body)
        return body

    def finish_callback(self, body):
        # Receipt can precede the real transport acknowledgement being committed.
        for _ in range(100):
            result = self.request('POST', '/bot/events', {'run_id': body['id'], 'state': 'final',
                'message': {'text': 'done'}}, status=(200, 409), headers={
                'X-BCN-Provider-Id': self.registration['provider_id'],
                'Authorization': 'Bearer ' + self.bot['bot_runtime_token']})
            if result.get('error') != 'transport_conflict':
                assert not result.get('error'), 'final callback rejected'
                return
            time.sleep(0.05)
        raise AssertionError('callback transport never became ready')

    def check_channel_bindings(self, signing_key, bot_account, bot_id, group_id):
        """Exercise both HTTP adapters against the same active channel accounts."""
        legacy = '/channels/bindings'
        public = '/openapi/v1/collaboration' + legacy

        def principal(user):
            token = _gateway_principal_token(user_id=user, username=user, tenant='alipay',
                                             signing_key=signing_key, issuer='gateway')
            return {'X-Mock-User-Id': user, 'X-Avernet-Principal': token}

        owner = principal('callere2eowner')
        group_request = {
            'channel_type': 'caller-e2e', 'account_ref': uuid.uuid4().hex,
            'target': {'group': {'group_id': group_id}}, 'outbound_visibility': 'full_transcript',
            'config': {'execution_mode': 'default'},
        }
        binding = self.request('POST', public, group_request, 201, owner)['data']
        assert binding['target'] == group_request['target']

        # A group cannot take the Bot's account, and a Bot cannot take the group's.
        to_group = dict(group_request, account_ref=bot_account)
        to_bot = dict(group_request, target={'bot': {'bot_id': bot_id}})
        for body, expected in (
            (to_group, {'type': 'bot', 'id': bot_id, 'name': 'Caller E2E Bot'}),
            (to_bot, {'type': 'group', 'id': group_id, 'name': 'Caller E2E Group'}),
        ):
            conflict = self.request('POST', legacy, body, 409)
            assert conflict['code'] == 'conflict'
            assert conflict['params']['conflicting_target'] == expected
            data = self.request('POST', public, body, 409, owner)['data']
            assert data['error_code'] == 'channel_binding_conflict'
            assert data['details'] == {'conflicting_target': expected}

        outsider = 'callere2eother'
        hidden = self.request('POST', legacy, to_bot, 409, {'X-Mock-User-Id': outsider})
        assert hidden['code'] == 'conflict' and 'conflicting_target' not in hidden['params']
        denied = self.request('POST', public, to_bot, 409, principal(outsider))
        assert denied['data'] == {'error_code': 'channel_binding_conflict'}
        for response in (hidden, denied):
            payload = json.dumps(response)
            assert group_id not in payload and 'Caller E2E Group' not in payload

        def by_target(channel):
            query = urlencode({'target_type': 'group', 'target_id': group_id, 'channel_type': channel})
            return self.request('GET', public + '/by-target?' + query, headers=owner)['data']

        page = by_target('caller-e2e')
        assert [item['id'] for item in page['items']] == [binding['id']]
        assert 'callback_url' not in page
        assert by_target('dingtalk')['callback_url'] == self.base + '/channels/dingtalk/callback'
        print('Channel conflicts, private group visibility and callback URL: PASS', flush=True)
        return binding

    def run(self, signing_key):
        self.request('POST', '/me/ensure-human')
        if self.environment == 'local' and self.credential_type == 'iam-token':
            check_group_create_contracts(self.request)
            check_definitions(self.request)
        trace_query = urlencode({
            'trace_secret': TRACE_QUERY_MARKER,
        })
        self.registration = self.request('POST', '/providers', {
            'name': 'Caller E2E', 'auth': {'mode': 'static_bearer'}, 'protocol_version': '2.0',
            'caller_capabilities': {
                'container_routing': 'ensure', 'supports_caller': True,
                'supports_isolation_binding': True, 'supports_observe_inject': False,
                'token_visibility': 'runtime_only',
            },
            'webhook_url': f'http://127.0.0.1:{self.provider.server_port}/callback?{trace_query}'})
        bot = self.request('POST', '/providers/' + self.registration['provider_id'] + '/bots', {
            'name': 'Caller E2E Bot', 'owners': ['callere2eowner'], 'provider_bot_ref': 'caller-bot'},
            headers={'Authorization': 'Bearer ' + self.registration['provider_admin_token']})
        self.bot = bot
        bot_id = bot['bot_uuid']
        self.request('PUT', '/bots/' + bot_id + '/visibility', {'visibility': 'public'})
        account, binding = self.binding(bot_id)
        group = self.request('POST', '/groups', {'driver_bot': bot_id, 'label': 'Caller E2E Group',
            'participants': [{'bot_uuid': bot_id}, {'bot_uuid': 'human_callere2eowner'}]})
        self.binding(bot_id, target={'group': {'group_id': group['id']}}, status=400)
        if self.environment == 'local' and self.credential_type == 'iam-token':
            group_binding = self.check_channel_bindings(signing_key, account, bot_id, group['id'])
        else:
            _, group_binding = self.binding(bot_id, 'default', target={'group': {'group_id': group['id']}})
        self.request('PATCH', '/channels/bindings/' + group_binding['id'],
            {'config': {'execution_mode': 'caller'}}, status=400)
        self.callback(account, credential=None, status=422)
        self.callback(account, credential='  ', status=422)
        self.callback(account, sender='', status=422)
        self.request('POST', '/channels/caller-e2e/callback', {}, status=401)
        assert self.provider.received.empty(), 'invalid caller reached provider'
        # Queue messages from distinct humans before transport is allowed.
        self.policy(True)
        self.callback(account, credential='test-token-a')
        self.callback(account, sender='userb', credential='test-token-b', kind='2')
        time.sleep(0.5)
        assert self.provider.received.empty(), 'queue pause ignored'
        # Disabling the binding cannot downgrade already accepted queued work.
        self.request('PATCH', '/channels/bindings/' + binding['id'], {'config': {'execution_mode': 'default'}})
        self.policy(False)
        seen = set()
        for _ in range(2):
            body = self.receive()
            ext = body['extensions']
            user = ext['caller_context']['subject']['ref']
            assert ext['caller_context']['subject']['kind'] == 'human'
            assert ext['caller_execution_token'] == {'type': self.credential_type, 'token': 'test-token-' + user[-1]}
            assert 'test-token-' not in json.dumps(body['message']), 'credential copied into message'
            seen.add(user)
            self.finish_callback(body)
        assert seen == {'usera', 'userb'}, 'caller contexts crossed'
        # Disable only new ingress; default messages must not inherit credentials.
        self.request('PATCH', '/channels/bindings/' + binding['id'], {'config': {'execution_mode': 'default'}})
        self.callback(account, credential='<test-token-default>')
        body = self.receive()
        assert 'caller_execution_token' not in body.get('extensions', {})
        self.finish_callback(body)
        self.request('PATCH', '/providers/' + self.registration['provider_id'],
            {'webhook_url': f'http://127.0.0.1:{self.provider.server_port}/sse'},
            headers={'Authorization': 'Bearer ' + self.registration['provider_admin_token']})
        self.request('PATCH', '/channels/bindings/' + binding['id'], {'config': {'execution_mode': 'caller'}})
        self.callback(account, credential='test-token-sse', conversation='sse-conversation')
        streamed = self.receive()
        self.streamed_run = streamed['id']
        assert streamed['extensions']['caller_execution_token'] == {'type': self.credential_type, 'token': 'test-token-sse'}
        # Queue another send, then the launcher restarts BCS. The real in-memory
        # cache is lost while the durable queue survives; it must fail closed.
        self.policy(True)
        self.callback(account, credential='test-token-lost', conversation='lost-conversation')
        print(f'Caller HTTP/queue/provider E2E: {self.checks} HTTP assertions passed', flush=True)

    def exclusive_channel_speaking(self, db_path, signing_key, business_log):
        """Compare channel and Workbench admission to the same real Session."""
        bot_id = self.bot['bot_uuid']
        bot_ref = segment(self.bot['provider_bot_ref'])
        provider_id = segment(self.registration['provider_id'])
        applied = self.request('PATCH', f'/providers/{provider_id}/bots/{bot_ref}/caller', {
            'snapshot': {'source_revision': 1, 'caller_identity': {'enabled': True}},
        }, headers={'Authorization': 'Bearer ' + self.registration['provider_admin_token']})
        assert applied['sync_status'] == 'applied', 'Caller snapshot not applied'
        # Hold dispatch while comparing the two ingress paths.
        self.policy(True)
        account, _ = self.binding(bot_id, 'default', group_chat_scope='per_sender')
        shared, _ = self.binding(bot_id, 'default', group_chat_scope='conversation_shared')
        sender = 'callere2eowner'

        def deliveries():
            with sqlite3.connect(f'file:{db_path}?mode=ro', uri=True) as db:
                return db.execute(
                    'SELECT group_id, session_id, status, '
                    "json_extract(semantic_projection_json, '$.caller_required') "
                    "FROM bcs_message_deliveries WHERE target_bot_id = ? AND status = 'queued'",
                    (bot_id,),
                ).fetchall()

        self.callback(account, sender=sender, credential=None, kind='2', status=422)
        self.callback(shared, sender=sender, kind='2', status=422, attest_sender=True)
        assert deliveries() == [], 'missing Caller identity or a shared Session bypassed admission'
        channel_message = self.callback(account, sender=sender, kind='2', attest_sender=True)
        rows = deliveries()
        assert len(rows) == 1 and rows[0][2:] == ('queued', 1), 'channel did not enqueue protected Caller work'
        group_id, session_id = rows[0][:2]

        # The Human is a Session member, not a Group member. Use the public
        # Session token so lease.acquire authorizes against this same Session.
        principal = _gateway_principal_token(user_id=sender, username=sender,
            tenant='alipay', signing_key=signing_key, issuer='gateway')
        ticket = self.request('POST', f'/openapi/v1/collaboration/sessions/{segment(session_id)}/token',
            headers={'X-Avernet-Principal': principal})
        ws = WorkbenchSocket(self.base, sender, group_id, session_id, session_ticket=ticket['data']['token'])
        try:
            connected = ws.receive(ws.connect_id)
            assert connected.get('ok') is True, connected
            params = {'group_id': group_id, 'session_id': session_id,
                      'bot_id': 'human_' + sender, 'mentions': [bot_id]}
            ws.send({'type': 'req', 'id': 'web-without-lease', 'method': 'chat.send',
                     'params': {**params, 'message': 'web must still be fenced'}})
            # The next request on this connection is a barrier after the
            # rejected submission, which need not produce a response frame.
            ws.send({'type': 'req', 'id': 'web-lease', 'method': 'lease.acquire',
                     'params': {'groupId': group_id}})
            acquired = ws.receive('web-lease')
            assert acquired.get('ok') is True, acquired
            assert deliveries() == rows, 'Workbench bypassed the lease in a channel Session'
            lease = acquired['payload']
            ws.send({'type': 'req', 'id': 'web-with-lease', 'method': 'chat.send',
                     'params': {**params, 'message': 'web with lease',
                                'leaseId': lease['leaseId'], 'leaseEpoch': lease['epoch']}})
            admitted = ws.receive('web-with-lease')
            assert admitted.get('ok') is True, admitted
            assert deliveries() == rows * 2, 'Workbench with a lease did not enqueue protected work'
        finally:
            ws.close()
        print('Exclusive channel Caller admission and unchanged Workbench lease fence: PASS', flush=True)

        self.policy(False)
        body = self.receive()
        assert body['extensions']['caller_execution_token']['type'] == self.credential_type
        assert body['extensions']['caller_execution_token']['token'] == channel_message['credential']
        deadline = time.monotonic() + 15
        with business_log.open('rb') as log:
            while time.monotonic() < deadline:
                position = log.tell()
                line = log.readline()
                if not line.endswith(b'\n'):
                    log.seek(position)
                    time.sleep(0.05)
                    continue
                event = json.loads(line)
                if event.get('message') == 'caller e2e channel final' and event.get('run_id') == body['id']:
                    assert event.get('source_im_message_id') == channel_message['message_id']
                    assert event.get('caller_dispatch') is True
                    break
            else:
                raise AssertionError('protected Caller reply never reached the originating channel')
        print('Protected Caller reply preserved the original channel message and Caller flag: PASS', flush=True)


def verify_network_traces(path, provider):
    raw = path.read_text()
    records = json.loads(raw)
    servers = [record for record in records if record['kind'] == 'http_server']
    clients = [record for record in records if record['kind'] == 'http_client']
    assert servers and clients, 'live server did not record both HTTP directions'
    assert all(record['trace_id'] == 'caller-network-e2e' for record in servers), 'incoming trace header lost'
    assert all(record['endpoint'] != '/health' for record in servers), 'health probe created a business trace'
    assert all('?' not in record['endpoint'] for record in records), 'query leaked into trace metadata'
    assert TRACE_QUERY_MARKER not in raw and 'test-token' not in raw, 'trace metadata contains credentials'
    assert any(record['outcome'] == 'Http(401)' for record in servers), 'business auth failure was not traced'
    assert any(record['outcome'] == 'Http(422)' for record in servers), 'business validation failure was not traced'
    indexed = {record['span_id']: record for record in clients}
    delivered = []
    while not provider.traces.empty():
        endpoint, trace_id, span_id = provider.traces.get_nowait()
        assert span_id and int(span_id) in indexed, 'Provider received no matching client trace'
        record = indexed[int(span_id)]
        assert record['trace_id'] == trace_id, 'client trace propagation changed on the wire'
        assert record['outcome'] == 'Http(200)', 'successful Provider call recorded an incorrect result'
        assert record['request_size'] > 0, 'Provider request size was not measured'
        assert record['response_size'] > 0, 'Provider response size was not measured'
        assert record['endpoint'] == f'http://127.0.0.1:{provider.server_port}' + endpoint.split('?')[0]
        delivered.append(endpoint)
    assert any(endpoint.startswith('/callback?') for endpoint in delivered), 'query sanitization was not exercised'
    assert '/sse' in delivered, 'streaming Provider delivery was not traced'
    print(f'Live network tracing: {len(servers)} server and {len(clients)} client records verified', flush=True)


def verify_caller_token_logs(root, story):
    diagnostic_lines = []
    for log_path in root.rglob('*.log'):
        for line in log_path.read_text().splitlines():
            line = re.sub(r'\x1b\[[0-9;]*m', '', line)
            if 'TEMP_PREPUB_CALLER_TOKEN' in line:
                diagnostic_lines.append(line)
            else:
                assert 'test-token' not in line, 'raw caller token escaped the diagnostic record'
    if story.environment == 'local':
        assert not diagnostic_lines, 'caller token diagnostic enabled outside preproduction'
        return
    expected = {
        body['id']: body['extensions']['caller_execution_token']['token']
        for body in story.delivered
        if 'caller_execution_token' in body.get('extensions', {})
    }
    observed = {}
    for line in diagnostic_lines:
        if line.startswith('{'):
            record = json.loads(line)
            run_id = record['run_id']
            value = json.loads(record['caller_token_json'])
        else:
            run = re.search(r'\brun_id=([^\s\x1b]+)', line)
            quoted_match = re.search(r'\bcaller_token_json=("(?:[^"\\]|\\.)*")', line)
            assert run and quoted_match, 'caller diagnostic missing correlation or JSON-quoted token'
            run_id = run[1]
            value = json.loads(quoted_match[1])
        # Console, text and JSON outputs may contain the same event.
        assert run_id not in observed or observed[run_id] == value, 'conflicting caller diagnostic values'
        observed[run_id] = value
    assert len(expected) == 3, 'expected two queued callers and one SSE caller'
    assert observed == expected, 'diagnostic tokens differ from the Provider wire values'
    print('Preproduction caller diagnostic matches actual Provider receipt: PASS', flush=True)


def verify_business_logs(root, traces, streamed_run):
    """Verify production formatters after the process drains its async writers."""
    records = {str(record['span_id']): record for record in json.loads(traces.read_text())}

    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in ('e2e_trace_id', 'e2e_span_id'):
                assert key not in result, f'duplicate correlation field: {key}'
            result[key] = value
        return result

    rows = [json.loads(line, object_pairs_hook=unique_fields)
            for line in (root / 'business.json.log').read_text().splitlines()]
    text = (root / 'business.text.log').read_text().splitlines()
    correlated = [row for row in rows if 'e2e_trace_id' in row]
    assert correlated, 'selected business logs have no provider identity'
    for row in rows:
        assert ('e2e_trace_id' in row) == ('e2e_span_id' in row), 'partial identity pair'
        if 'e2e_span_id' not in row:
            continue
        assert row.get('log_class') == 'business_key', 'unselected event enriched'
        assert row['target'] != 'bcn_otel', 'OTel event enriched'
        record = records[row['e2e_span_id']]
        assert row['e2e_trace_id'] == record['trace_id'], 'log identity disagrees with network record'
        if row.get('event_code') == 'http.request.response_ready':
            assert record['kind'] == 'http_server'
            assert record['outcome'] == f'Http({row["status"]})', 'log status disagrees with response'
            assert isinstance(row['status'], int) and isinstance(row['duration_ms'], (int, float))
            suffix = f'e2e_trace_id={row["e2e_trace_id"]} e2e_span_id={row["e2e_span_id"]}'
            matching = [line for line in text if 'http.request.response_ready' in line
                        and f'request_id={row["request_id"]} ' in line]
            assert len(matching) == 1 and matching[0].endswith(suffix), 'text/JSON identities differ'
    responses = [row for row in correlated if row.get('event_code') == 'http.request.response_ready']
    assert {200, 401, 422} <= {row['status'] for row in responses}, 'success/auth/validation logs not covered'
    starts = [row for row in rows if row.get('message') == 'http.request.started']
    assert starts and all('e2e_trace_id' not in row for row in starts), 'ordinary request logs enriched'
    health = [row for row in rows if row.get('event_code') == 'http.request.response_ready'
              and row.get('route') == '/health']
    assert health and all('e2e_trace_id' not in row for row in health), 'excluded health scope enriched'
    closes = [row for row in rows if row.get('event_code') == 'sse.closed'
              and row.get('run_id') == streamed_run]
    assert len(closes) == 1, 'expected exactly one streaming close summary'
    assert closes[0]['reason'] == 'terminal' and closes[0]['saw_terminal'] is True
    assert closes[0]['frames'] == 1, 'diagnostics changed delivered SSE frames'
    print(f'Live business log correlation: {len(correlated)} selected events; text/JSON, excluded scopes and SSE verified', flush=True)


def run_story(binary, environment, credential_type='iam-token'):
    provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    provider.received = queue.Queue()
    provider.traces = queue.Queue()
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix='bcs-caller-e2e-') as directory:
        root = Path(directory)
        port, key = free_port(), uuid.uuid4().hex
        config = json.loads(subprocess.check_output([binary, '--print-config']))
        config.update({'bind': '127.0.0.1', 'port': port, 'store_messages': True,
            'strict_container_validation': False, 'bcs_endpoint': f'http://127.0.0.1:{port}',
            'auth': {'chain': ['local'], 'allow_mock_headers': True, 'mock_user_id': 'callere2eowner'},
            'gateway_principal': {'signing_key_env': 'CALLER_E2E_SIGNING_KEY'},
            'channels': {'enabled': True, 'providers': {'caller-e2e': {'enabled': True, 'ingress_key': key, 'credential_type': credential_type}}},
            'database': {'type': 'sqlite', 'sqlite': {'path': str(root / 'bcs.db')}},
            'security': {'outbound_url': {'block_private_networks': True, 'allow_loopback': True}},
            'llm': {'type': 'none'}, 'bcsfuse': {'enabled': False}})
        if environment == 'local' and credential_type == 'iam-token':
            signing_key = subprocess.check_output(['openssl', 'genpkey', '-algorithm', 'ED25519'])
            public_key = subprocess.check_output(['openssl', 'pkey', '-pubout'], input=signing_key)
            config['caller_identity'] = {'plugin': 'jwt', 'jwt': {
                'issuer': 'bcs-caller-e2e', 'signing_kid': 'local-fixture',
                'signing_key_pem': signing_key.decode(), 'pseudonym_key_hex': uuid.uuid4().hex * 2,
                'public_keys': [{'kid': 'local-fixture', 'public_pem': public_key.decode()}],
                'max_ttl_seconds': 300,
            }}
        config['logging'].update(default_level='debug', console=True)
        # Both production formatters see the same real request events. Keep
        # outputs inside this process fixture; no formatter/core calls in tests.
        config['logging']['outputs'].extend([
            {'name': f'business-{fmt}', 'path': str(root), 'file': f'business.{fmt}.log',
             'level': 'debug', 'format': fmt, 'targets': ['*']}
            for fmt in ('text', 'json')
        ])
        config['secret'] = {'provider': 'env', 'providers': {'env': {'prefix': 'BCS_SECRET_'}}}
        config['bots_base_dir'] = str(root / 'bots')
        config['session_files']['backend'] = {'data_dir': str(root / 'files')}
        config['collaboration']['templates']['base_dir'] = str(root / 'templates')
        # The printed default has no api.auth (raw default, never a startable
        # V1 server config); the live V1 chain
        # must be explicit. The signing reference resolves through BCS_SECRET_.
        config['api'] = {'auth': {
            'chain': ['gateway'],
            'gateway': {
                'issuers': ['gateway', 'backend'], 'audience': 'bcs', 'key_id': 'bare',
                'signing_key_secret': 'bcs-api-principal-signing-key',
            },
        }}
        config_path = root / f'bcs-config-{environment}.json'
        (root / "catalog-labels.toml").write_bytes((Path(__file__).resolve().parents[2] / "configs/catalog-labels.toml").read_bytes())
        config_path.write_text(json.dumps(config))
        # The Principal key is independent of the channel ingress key.
        principal_key = uuid.uuid4().hex
        env = dict(os.environ, SERVER_ENV=environment,
                   BCS_SECRET_BCN_GROUP_SESSION_WS_JWT=uuid.uuid4().hex)
        # Public/default composition remains policy-free. The preproduction run
        # hosts a synthetic deployment policy, never the enterprise mapping.
        policy_args = ['--provider-request-headers'] if environment == 'pre' else []
        env = isolated_principal_env(env, key=principal_key,
                                     legacy_key_env='CALLER_E2E_SIGNING_KEY')
        # Keep instrumented LLVM_PROFILE_FILE from the runner for real server coverage.
        with (root / 'server.log').open('w') as log:
            traces = root / 'network-traces.json'
            process = subprocess.Popen([binary, '-c', str(config_path), '--trace-output', str(traces), *policy_args],
                cwd=root, env=env, stdout=log, stderr=log)
            try:
                story = Story(f'http://127.0.0.1:{port}', key, provider, environment, credential_type)
                for _ in range(150):
                    if process.poll() is not None:
                        raise RuntimeError('test BCS exited during startup; ' + (root / 'server.log').read_text()[-2000:])
                    try:
                        story.request('GET', '/health')
                        break
                    except (OSError, urllib.error.URLError):
                        time.sleep(0.2)
                else:
                    raise RuntimeError('test BCS startup timed out')
                story.run(principal_key)
                for _ in range(100):
                    with sqlite3.connect(f'file:{root / "bcs.db"}?mode=ro', uri=True) as db:
                        streamed_status = db.execute('SELECT status FROM bcs_message_deliveries WHERE run_id = ?', (story.streamed_run,)).fetchone()
                    if streamed_status == ('completed',):
                        break
                    time.sleep(0.05)
                else:
                    raise AssertionError('SSE final did not complete the queued run')
                with sqlite3.connect(f'file:{root / "bcs.db"}?mode=ro', uri=True) as db:
                    queued = db.execute("SELECT delivery_id FROM bcs_message_deliveries WHERE status = 'queued'").fetchall()
                assert len(queued) == 1, 'expected one paused caller delivery'
                process.send_signal(signal.SIGTERM)
                process.wait(timeout=30)
                assert process.returncode == 0, 'traced BCS did not shut down cleanly'
                verify_network_traces(traces, provider)
                verify_business_logs(root, traces, story.streamed_run)
                traced_lines = len((root / 'business.json.log').read_text().splitlines())
                process = subprocess.Popen([binary, '-c', str(config_path), *policy_args], cwd=root, env=env, stdout=log, stderr=log)
                for _ in range(150):
                    if process.poll() is not None:
                        raise RuntimeError('test BCS exited during cache-loss restart')
                    try:
                        story.request('GET', '/health')
                        break
                    except (OSError, urllib.error.URLError):
                        time.sleep(0.2)
                else:
                    raise RuntimeError('cache-loss restart timed out')
                story.policy(False)
                for _ in range(150):
                    with sqlite3.connect(f'file:{root / "bcs.db"}?mode=ro', uri=True) as db:
                        status = db.execute('SELECT status FROM bcs_message_deliveries WHERE delivery_id = ?', queued[0]).fetchone()[0]
                    if status == 'failed':
                        break
                    time.sleep(0.2)
                else:
                    raise AssertionError('missing caller credential did not fail closed')
                assert provider.received.empty(), 'cache loss fell back to provider identity'
                print('Durable queue/cache-loss restart fails closed: PASS', flush=True)
                if environment == 'local' and credential_type == 'iam-token':
                    story.exclusive_channel_speaking(root / 'bcs.db', env['CALLER_E2E_SIGNING_KEY'],
                                                    root / 'business.json.log')
            finally:
                process.send_signal(signal.SIGTERM)
                process.wait(timeout=30)
                provider.shutdown()
            restarted = [json.loads(line) for line in
                         (root / 'business.json.log').read_text().splitlines()[traced_lines:]]
            assert any(row.get('log_class') == 'business_key' for row in restarted)
            assert all('e2e_trace_id' not in row and 'e2e_span_id' not in row for row in restarted), \
                'provider-free restart fabricated or retained a log identity'
            # Read-only inspection: no test writes to the queue or canonical stores.
            with sqlite3.connect(f'file:{root / "bcs.db"}?mode=ro', uri=True) as db:
                durable = '\n'.join(db.iterdump())
            assert 'test-token' not in durable, 'raw caller token persisted in SQLite'
            verify_caller_token_logs(root, story)
            print(f'Caller credential persistence and {environment} log policy: PASS', flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', required=True)
    parser.add_argument('--environment', choices=('local', 'pre'))
    args = parser.parse_args()
    binary = str(Path(args.binary).resolve())
    environments = (args.environment,) if args.environment else ('local', 'pre')
    for environment in environments:
        run_story(binary, environment)
    if not args.environment:
        # A deployment-owned label must survive admission/cache/queue/HTTP,
        # without teaching public BCS any provider-specific credential names.
        run_story(binary, 'local', 'test-proof')

        # History needs its own cutoff without changing the other Caller stories.
        from history.session_history import check_history
        check_history(binary)

        # Provider administration restarts an isolated server with an explicit allowlist.
        from providers.lifecycle import check_lifecycle
        check_lifecycle(binary)


if __name__ == '__main__':
    main()
