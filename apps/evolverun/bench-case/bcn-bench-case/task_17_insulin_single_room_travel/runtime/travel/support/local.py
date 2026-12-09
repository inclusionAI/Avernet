"""Own one service process and inject only a seat-bound CLI ticket into each workspace."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .authority import COORDINATOR, COORDINATOR_AUTHORITY, ORIGINAL_AUTHORITY


CONTROL_STATUS_TIMEOUT_SECONDS = 30
TURN_REGISTRATION_TIMEOUT_SECONDS = 60


def rpc(url, token, path, data, timeout=30):
    request = Request(url + path, data=json.dumps(data, allow_nan=False).encode(),
                      headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=timeout) as response: return json.load(response)
    except HTTPError as error:
        # Admin errors are surfaced without copying bearer credentials or request headers.
        status = error.code
        error.close()
        raise RuntimeError('Shopping service request failed: ' + str(status)) from None


class LocalShopping:
    service_name = 'shopping'
    context_directory = '.shopping'
    tool_filename = 'shopping_tools.py'

    def __init__(self, case, environment, run_dir, spec, *, coordinator_checkout=False):
        self.spec = spec
        self.case, self.environment, self.run_dir = Path(case).resolve(), Path(environment).resolve(), Path(run_dir).resolve()
        self.process = self.log = None
        self.directory = self.run_dir / (self.service_name + '-service')
        self.actor_tokens = {role: secrets.token_urlsafe(32) for role in self.spec.seats}
        self.authority = COORDINATOR_AUTHORITY if coordinator_checkout else ORIGINAL_AUTHORITY
        if coordinator_checkout:
            self.actor_tokens[COORDINATOR] = secrets.token_urlsafe(32)
        self.admin_token = secrets.token_urlsafe(32)
        self.url = ''

    def prepare(self):
        raw = (self.case / 'source/asset-manifest.json').read_bytes()
        self.manifest = json.loads(raw)
        if (self.manifest['scenario'] != self.spec.scenario
                or self.manifest['participants'] != len(self.spec.seats)
                or self.manifest['seed_key'] != self.spec.seed_key):
            raise ValueError('Case manifest and shopping configuration disagree')
        metadata = json.loads((self.environment / 'environment.json').read_text())
        expected = hashlib.sha256(raw).hexdigest()
        if metadata.get('asset_manifest_sha256') != expected or metadata.get('controls_passed') is not True:
            raise ValueError('Prepare the shopping environment first')
        archive = self.environment / 'mamubench.tar.gz'
        if hashlib.sha256(archive.read_bytes()).hexdigest() != self.manifest['archive']['sha256']:
            raise ValueError('Pinned shopping archive changed')
        for name, sha in self.manifest['source_files'].items():
            if hashlib.sha256((self.environment / 'upstream' / name).read_bytes()).hexdigest() != sha:
                raise ValueError('Prepared upstream file changed: ' + name)
        self.directory.mkdir()
        ready = self.directory / 'ready.json'
        config = {'upstream': str(self.environment / 'upstream'),
                  'actor_tokens': {token: COORDINATOR if role == COORDINATOR else self.spec.seats[role]
                                   for role, token in self.actor_tokens.items()},
                  'authority_model': self.authority,
                  'admin_token': self.admin_token, 'output': str(self.directory / 'state'),
                  'ready': str(ready)}
        path = self.directory / 'private-config.json'
        path.write_text(json.dumps(config)); path.chmod(0o600)
        self.log = (self.directory / 'service.log').open('w')
        env = {'PATH': os.defpath, 'LANG': 'en_US.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
               'PYTHONNOUSERSITE': '1'}
        self.process = subprocess.Popen([metadata['python'], '-I', '-B', str(self.case / 'runtime/server.py'),
                                         '--config', str(path)], cwd=self.directory, env=env,
                                        stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
                                        start_new_session=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.process.poll() is not None: raise RuntimeError('Shopping service exited during startup')
            if ready.is_file():
                self.url = json.loads(ready.read_text())['url']
                with urlopen(self.url + '/health', timeout=2) as response:
                    if json.load(response).get('ready'): return
            time.sleep(0.1)
        raise TimeoutError('Shopping service startup timed out')

    def inject(self, workspaces):
        seats = set(self.spec.seats)
        if (COORDINATOR in workspaces) != (self.authority == COORDINATOR_AUTHORITY):
            raise ValueError('Coordinator workspace and shopping authority must agree')
        if set(workspaces) == {'solo'}:
            workspace = Path(workspaces['solo'])
            directory = workspace / self.context_directory
            directory.mkdir()
            path = directory / 'context.json'
            path.write_text(json.dumps({'url': self.url, 'actors': self.actor_tokens}))
            path.chmod(0o600)
            shutil.copyfile(self.case / 'runtime/tools' / self.tool_filename, workspace / self.tool_filename)
            return
        if set(workspaces) not in (seats, seats | {'coordinator'}):
            raise ValueError('Expected the complete per-case user roster and optional independent coordinator')
        # Separate coordinator identity; no user impersonation or pooled memories.
        for role in self.actor_tokens:
            workspace = Path(workspaces[role])
            directory = workspace / self.context_directory
            directory.mkdir()
            (directory / 'context.json').write_text(json.dumps({'url': self.url, 'token': self.actor_tokens[role]}))
            (directory / 'context.json').chmod(0o600)
            shutil.copyfile(self.case / 'runtime/tools' / self.tool_filename, workspace / self.tool_filename)

    def start(self):
        return rpc(self.url, self.admin_token, '/admin/start', {})

    def configure_turns(self, actors):
        tokens = {actor: secrets.token_urlsafe(32) for actor in actors}
        rpc(self.url, self.admin_token, '/admin/configure-turns',
            {'tokens': {token: actor for actor, token in tokens.items()}})
        return {actor: {'url': self.url, 'token': token} for actor, token in tokens.items()}

    def turn_status(self, *, timeout=CONTROL_STATUS_TIMEOUT_SECONDS):
        return rpc(self.url, self.admin_token, '/admin/turn-status', {}, timeout=timeout)

    def await_turn_registration(self, actors):
        deadline = time.monotonic() + TURN_REGISTRATION_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            state = self.turn_status(timeout=max(.1, min(CONTROL_STATUS_TIMEOUT_SECONDS, remaining)))
            if state['failed']: raise RuntimeError('Native turn gate failed')
            if set(state['registered']) == set(actors): return
            time.sleep(.1)
        raise RuntimeError('BCN plugin did not register the native turn gate; rebuild the plugin')

    def committed(self):
        return rpc(self.url, self.admin_token, '/admin/commit-status', {}, timeout=CONTROL_STATUS_TIMEOUT_SECONDS)['committed']

    def freeze(self, artifacts):
        result = rpc(self.url, self.admin_token, '/admin/freeze', {})
        destination = Path(artifacts)
        shutil.copyfile(self.directory / ('state/' + self.service_name + '-evidence.json'),
                        destination / (self.service_name + '-evidence.json'))
        events = self.directory / 'state/events.jsonl'
        if events.exists(): shutil.copyfile(events, destination / (self.service_name + '-events.jsonl'))
        return result

    def release(self):
        if self.process and self.process.poll() is None:
            try: rpc(self.url, self.admin_token, '/admin/shutdown', {})
            except Exception:
                if self.process.poll() is None: self.process.terminate()
            try: self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill(); self.process.wait(timeout=5)
        if self.log: self.log.close()
        return {self.service_name + '_service_stopped': self.process is None or self.process.poll() is not None}
