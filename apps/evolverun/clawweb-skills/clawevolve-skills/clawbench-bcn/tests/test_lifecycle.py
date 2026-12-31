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
        server.body = b'{"terminated":true,"group_id":"g","status":"completed"}'
        self.url = f'127.0.0.1:{server.server_port}'
        (root / '.bcs/session.json').write_text(json.dumps(
            dict(token='test-session', bcs_url=f'ws://{self.url}/api/ws/bot')))
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        env = patch.dict(os.environ, {'BOT_DATA_DIR': str(root)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def terminate(self):
        client = BcnAdapter('unused', 'http://' + self.url, os.environ.copy())
        lifecycle.terminate_group(client, 'g')

    def test_cleanup_identity(self):
        self.terminate()
        route, headers, body = self.server.requests[0]
        self.assertEqual((route, body), ('/groups/g/terminate', b''))
        self.assertEqual(headers['Authorization'], 'Bearer test-session')
        with patch.dict(os.environ, BCN_BOT_TOKEN='override', BCN_ACTOR_BOT_ID='driver', BCS_COOKIE='test=1'):
            self.terminate()
        headers = self.server.requests[1][1]
        self.assertEqual(headers['Authorization'], 'Bearer override')
        self.assertEqual(headers['X-BCN-Actor-Bot-Id'], 'driver')
        self.assertEqual(headers['Cookie'], 'test=1')

    def test_cleanup_requires_business_confirmation(self):
        for body in [dict(code='USER_NOT_LOGIN'), dict(terminated=True, group_id='other', status='completed'),
                     dict(terminated=False, group_id='g', status='running')]:
            self.server.body = json.dumps(body).encode()
            with self.assertRaises(RuntimeError):
                self.terminate()

    def test_fail_closed(self):
        with patch.dict(os.environ, BCN_AUTH_MODE='agentpass-subbots'):
            with self.assertRaises(RuntimeError):
                self.terminate()
        self.assertFalse(self.server.requests)
        for count, status in enumerate((403, 409, 302, None), 1):
            self.server.status = status
            with self.assertRaises((RuntimeError, lifecycle.http.client.RemoteDisconnected)):
                self.terminate()
            self.assertEqual(len(self.server.requests), count)
