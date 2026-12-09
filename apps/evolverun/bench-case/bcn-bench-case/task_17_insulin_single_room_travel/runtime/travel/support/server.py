"""Owned loopback shopping service. Actor identity comes from server-side token binding."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading

from .authority import ORIGINAL_AUTHORITY


def strict_json(data):
    def invalid(value): raise ValueError('Nonfinite JSON numbers are not allowed')
    return json.loads(data, parse_constant=invalid)


def serve(config, load_world, backend_type):
    world, row, contract, score_contract = load_world(config['upstream'])
    backend = backend_type(world, row, contract, score_contract, config['output'])
    backend.configure_authority(config.get('authority_model', ORIGINAL_AUTHORITY))
    tokens = config['actor_tokens']
    admin = config['admin_token']

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass

        def reply(self, code, data):
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try: self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError): pass

        def do_GET(self):
            self.reply(200 if self.path == '/health' else 404,
                       {'ready': True} if self.path == '/health' else {'error': 'Not found'})

        def do_POST(self):
            token = self.headers.get('Authorization', '').removeprefix('Bearer ')
            is_admin = secrets.compare_digest(token, admin)
            seat = next((seat for candidate, seat in tokens.items()
                         if secrets.compare_digest(candidate, token)), None)
            turn_actor = backend.turn_window.actor(token)
            if not is_admin and seat is None and turn_actor is None:
                self.reply(403, {'error': 'Unauthenticated'}); return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 32768: raise ValueError('Invalid request size')
                data = strict_json(self.rfile.read(length))
                if not isinstance(data, dict): raise ValueError('Expected object')
                if self.path.startswith('/turn/') and turn_actor is not None:
                    result = backend.turn_window.call(turn_actor, self.path.removeprefix('/turn/'), data)
                elif self.path == '/action' and seat is not None:
                    if set(data) != {'command', 'arguments'}: raise ValueError('Unexpected request fields')
                    result = backend.call(seat, data['command'], data['arguments'])
                elif self.path == '/admin/start' and is_admin:
                    if data: raise ValueError('No start arguments')
                    result = backend.start()
                elif self.path == '/admin/freeze' and is_admin:
                    if data: raise ValueError('No freeze arguments')
                    result = backend.freeze()
                elif self.path == '/admin/commit-status' and is_admin:
                    if data: raise ValueError('No commit-status arguments')
                    result = backend.commit_status()
                elif self.path == '/admin/configure-turns' and is_admin:
                    if set(data) != {'tokens'}: raise ValueError('Expected native turn identities')
                    backend.turn_window.configure(data['tokens']); result = {'ok': True}
                elif self.path == '/admin/turn-status' and is_admin:
                    if data: raise ValueError('No turn-status arguments')
                    result = backend.turn_window.status()
                elif self.path == '/admin/shutdown' and is_admin:
                    self.reply(200, {'stopping': True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                else:
                    self.reply(403, {'error': 'Not authorized'}); return
                self.reply(200, result)
            except (ValueError, TypeError, KeyError) as error:
                self.reply(400, {'error': type(error).__name__, 'message': str(error)})
            except Exception as error:
                backend.failed = True
                self.reply(500, {'error': type(error).__name__})

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    Path(config['ready']).write_text(json.dumps({'url': 'http://127.0.0.1:' + str(server.server_port)}))
    try: server.serve_forever(poll_interval=0.1)
    finally: server.server_close()


def main(case, load_world, backend_type):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    serve(json.loads(args.config.read_text()), load_world, backend_type)
