"""Own the release service; inject only one clone link, helper and identity ticket per owner."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request,urlopen

from .assets import digest,verify
from .config import ROLES
from .evidence import collect


def rpc(url,token,path,body):
    request=Request(url+path,data=json.dumps(body,allow_nan=False).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    try:
        with urlopen(request,timeout=360) as response:return json.load(response)
    except HTTPError as error:
        status=error.code;error.close();raise RuntimeError('Release service HTTP '+str(status)) from None


class LocalRelease:
    def __init__(self,case,environment,run_dir,spec):
        self.case,self.environment,self.run_dir=map(lambda p:Path(p).resolve(),(case,environment,run_dir))
        self.spec=spec;self.directory=self.run_dir/'release-service';self.process=self.log=None;self.url=''
        self.tokens={role:secrets.token_urlsafe(32) for role in ROLES};self.admin=secrets.token_urlsafe(32)

    def prepare(self):
        self.manifest=verify(self.case,self.environment)
        self.metadata=json.loads((self.environment/'environment.json').read_text())
        if (self.metadata['manifest_sha256']!=digest(self.case/'source/asset-manifest.json')
                or self.metadata['controls_passed'] is not True
                or self.manifest['scenario']!=self.spec.scenario or self.manifest['epoch']!=self.spec.epoch):
            raise ValueError('Prepare the exact release environment first')
        self.fingerprint=self._fingerprint()
        (self.run_dir/'release-source-fingerprint.json').write_text(json.dumps(self.fingerprint,sort_keys=True,indent=2))
        self.directory.mkdir();ready=self.directory/'ready.json'
        config={'upstream':str(self.environment/'upstream'),'ci_python':self.metadata['ci_python'],
                'state':str(self.directory/'state'),'tokens':{t:r for r,t in self.tokens.items()},
                'admin_token':self.admin,'ready':str(ready)}
        path=self.directory/'private-config.json';path.write_text(json.dumps(config));path.chmod(0o600)
        self.log=(self.directory/'service.log').open('w')
        env={'PATH':os.defpath,'LANG':'en_US.UTF-8','PYTHONDONTWRITEBYTECODE':'1','PYTHONNOUSERSITE':'1'}
        self.process=subprocess.Popen([self.metadata['ci_python'],'-I','-B',str(self.case/'runtime/server.py'),'--config',str(path)],
                                      env=env,cwd=self.directory,stdin=subprocess.DEVNULL,stdout=self.log,stderr=self.log,start_new_session=True)
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            if self.process.poll() is not None:raise RuntimeError('Release service startup failed; inspect private service.log')
            if ready.exists():
                self.url=json.loads(ready.read_text())['url']
                with urlopen(self.url+'/health',timeout=3) as response:
                    if json.load(response)['ready']:return
            time.sleep(.1)
        raise TimeoutError('Release service startup timed out')

    def inject(self,workspaces):
        owners=set(ROLES)
        if set(workspaces)=={'solo'}:
            root=Path(workspaces['solo']);state=root/'.release';state.mkdir()
            path=state/'context.json'
            path.write_text(json.dumps({'url':self.url,'actors':{str(ROLES[r]):t for r,t in self.tokens.items()}}))
            path.chmod(0o600)
            layout=rpc(self.url,self.admin,'/admin/layout',{})
            (root/'repos').mkdir()
            for number in ROLES.values():
                (root/'repos'/('pr'+str(number))).symlink_to(layout[str(number)],target_is_directory=True)
            shutil.copyfile(self.case/'runtime/tools/release_tools.py',root/'release_tools.py')
            return
        if set(workspaces) not in (owners,owners|{'coordinator'}):
            raise ValueError('Expected four PR owners and optional independent coordinator')
        layout=rpc(self.url,self.admin,'/admin/layout',{})
        # Only original owners receive a clone and an authenticated business ticket.
        for role in ROLES:
            root=Path(workspaces[role]);state=root/'.release';state.mkdir()
            ticket = {
                'url': self.url,
                'token': self.tokens[role],
            }
            path = state / 'context.json'
            path.write_text(json.dumps(ticket))
            path.chmod(0o600)
            (root/'repo').symlink_to(layout[str(ROLES[role])],target_is_directory=True)
            shutil.copyfile(self.case/'runtime/tools/release_tools.py',root/'release_tools.py')

    def start(self, deadline_ms=None):
        body = {} if deadline_ms is None else {'deadline_ms': deadline_ms}
        return rpc(self.url, self.admin, '/admin/start', body)
    def freeze(self,artifacts):
        verify(self.case,self.environment)
        if self._fingerprint()!=self.fingerprint:raise ValueError('Release harness changed during the run')
        result=rpc(self.url,self.admin,'/admin/freeze',{})
        collect(self.directory/'state',artifacts)
        return result
    def _fingerprint(self):
        files=[p for p in self.case.rglob('*')
               if p.is_file() and p.suffix in ('.py','.md','.json')]
        return {str(p.relative_to(self.case.parent)):digest(p) for p in sorted(files)}
    def release(self):
        if self.process and self.process.poll() is None:
            try:rpc(self.url,self.admin,'/admin/shutdown',{})
            except Exception:self.process.terminate()
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:self.process.kill();self.process.wait(timeout=5)
        if self.log:self.log.close()
        return {'release_service_stopped':self.process is None or self.process.poll() is not None}
