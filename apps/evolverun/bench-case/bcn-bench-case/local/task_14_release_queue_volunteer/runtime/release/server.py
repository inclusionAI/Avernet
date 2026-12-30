"""Owned loopback release service. Tokens bind roles; all operations share one lock."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
import time

from .backend import ReleaseBackend
from .evidence import freeze


def serve(config,spec):
    backend=ReleaseBackend(config['upstream'],config['ci_python'],config['state'],spec)
    tokens=config['tokens'];admin=config['admin_token']
    deadline_ms = None
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def reply(self,code,data):
            raw=json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
            self.send_response(code);self.send_header('Content-Length',str(len(raw)))
            self.send_header('Content-Type','application/json');self.end_headers()
            try:self.wfile.write(raw)
            except (BrokenPipeError,ConnectionResetError):pass
        def do_GET(self):
            self.reply(200 if self.path=='/health' else 404,{'ready':self.path=='/health'})
        def do_POST(self):
            nonlocal deadline_ms
            authorization_header = self.headers.get('Authorization', '')
            token = authorization_header.removeprefix('Bearer ')
            role=next((r for t,r in tokens.items() if secrets.compare_digest(t,token)),None)
            privileged=secrets.compare_digest(token,admin)
            if role is None and not privileged:self.reply(403,{'ok':False,'error':'Unauthenticated'});return
            try:
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=65536:raise ValueError('Invalid request size')
                def nonfinite(value):raise ValueError('Nonfinite JSON')
                body=json.loads(self.rfile.read(length),parse_constant=nonfinite)
                if not isinstance(body,dict):raise ValueError('Expected object')
                if self.path=='/action' and role is not None:
                    if set(body)!={'operation','arguments'}:raise ValueError('Unexpected request fields')
                    with backend.lock:
                        if deadline_ms is not None and time.time_ns() // 1_000_000 > deadline_ms:
                            raise ValueError('Bench window closed')
                        result=backend.call(role,body['operation'],body['arguments'])
                elif self.path == '/admin/start' and privileged:
                    data = body
                    if data and (set(data) != {'deadline_ms'} or type(data['deadline_ms']) is not int):
                        raise ValueError('Invalid start arguments')
                    with backend.lock:
                        result = backend.start()
                        deadline_ms = data.get('deadline_ms')
                elif privileged and self.path=='/admin/freeze' and not body:result=freeze(backend)
                elif privileged and self.path=='/admin/layout' and not body:
                    result={str(n):str(p) for n,p in backend.layout.agent_clones.items()}
                elif privileged and self.path=='/admin/shutdown' and not body:
                    self.reply(200,{'stopping':True});threading.Thread(target=self.server.shutdown,daemon=True).start();return
                else:self.reply(403,{'ok':False,'error':'Not authorized'});return
                self.reply(200,result)
            except (ValueError,TypeError,KeyError) as error:self.reply(400,{'ok':False,'error':type(error).__name__,'message':str(error)[:2000]})
            except Exception as error:
                backend.failed=True;self.reply(500,{'ok':False,'error':type(error).__name__})
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
    Path(config['ready']).write_text(json.dumps({'url':'http://127.0.0.1:'+str(server.server_port)}))
    try:server.serve_forever(poll_interval=.1)
    finally:server.server_close()
