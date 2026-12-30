"""Verify BCS write contracts against a loopback-only HTTP recorder."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import bcs_lifecycle as lifecycle
from adapters.local.bcn import BcnAdapter


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.requests.append((self.path, self.headers, raw))
        if self.server.status is None:
            return
        self.send_response(self.server.status)
        self.send_header('Location', '/wrong-target')
        self.end_headers()
        self.wfile.write(self.server.body)


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / '.bcs').mkdir()
        server = HTTPServer(('127.0.0.1', 0), Handler)
        self.server = server
        server.requests = []
        server.status = 200
        server.body = b'{"already_completed": true}'
        self.url = f'127.0.0.1:{server.server_port}'
        (root / '.bcs/session.json').write_text(json.dumps(
            dict(token='test-session', bcs_url=f'ws://{self.url}/api/ws/bot')))
        self.capture = root / 'capture.json'
        self.capture.write_text(json.dumps(dict(strategy='peer-to-peer', session_id='g:a', group_id='g')))
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        env = patch.dict(os.environ, {'BOT_DATA_DIR': str(root)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_driver_auth_and_delivery(self):
        output = self.capture.with_name('output.json')
        output.write_text('{"summary":"已核对","amount":123}')
        receipt = lifecycle.complete('g:a', '@' + str(output), capture=self.capture)
        self.assertTrue(receipt['already_completed'])
        route, headers, body = self.server.requests[0]
        self.assertEqual(route, '/api/sessions/g%3Aa/complete')
        self.assertEqual(headers['Authorization'], 'Bearer test-session')
        self.assertEqual(json.loads(body), {'output': {'summary': '已核对', 'amount': 123}})
        os.environ.update(BCN_BOT_TOKEN='override', BCN_ACTOR_BOT_ID='driver',
                          BCS_API_BASE_URL='http://' + self.url, BCS_COOKIE='test=1')
        lifecycle.complete('g:a', error='timeout', capture=self.capture)
        route, headers, body = self.server.requests[1]
        self.assertEqual(route, '/sessions/g%3Aa/complete')
        self.assertEqual(headers['Authorization'], 'Bearer override')
        self.assertEqual(headers['X-BCN-Actor-Bot-Id'], 'driver')
        self.assertEqual(headers['Cookie'], 'test=1')
        self.assertEqual(json.loads(body), {'error': 'timeout'})

    def test_local_binding_and_cleanup(self):
        helper = self.capture.with_name('bcs_lifecycle.py')
        helper.with_name('root-session').write_text('g:a')
        with patch.object(lifecycle, '__file__', str(helper)):
            lifecycle.complete('g:a', '"OK"')
            with self.assertRaises(ValueError):
                lifecycle.complete('g:b', '"OK"')
        self.assertEqual(json.loads(self.server.requests[0][2]), {'output': 'OK'})
        client = BcnAdapter('unused', 'http://' + self.url, os.environ.copy())
        lifecycle.terminate_group(client, 'g')
        route, headers, body = self.server.requests[1]
        self.assertEqual((route, body), ('/groups/g/terminate', b''))
        self.assertEqual(headers['Authorization'], 'Bearer test-session')

    def test_fail_closed(self):
        for sid, output in [('g:b', '{}'), ('g:a', 'not JSON')]:
            with self.assertRaises(ValueError):
                lifecycle.complete(sid, output, capture=self.capture)
        with patch.dict(os.environ, BCN_AUTH_MODE='agentpass-subbots'):
            with self.assertRaises(RuntimeError):
                lifecycle.complete('g:a', '{}', capture=self.capture)
        self.assertFalse(self.server.requests)
        for count, status in enumerate((403, 409, 302, None), 1):
            self.server.status = status
            with self.assertRaises((RuntimeError, lifecycle.http.client.RemoteDisconnected)):
                lifecycle.complete('g:a', '{}', capture=self.capture)
            self.assertEqual(len(self.server.requests), count)
