"""Serialize real Git-backed operations; preserve original queue and check physics."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import threading
import time

from .config import ROLES
from .git_ops import publish, validate_tree
from .upstream import load, paper_releasing_md


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


class ReleaseBackend:
    def __init__(self, upstream, ci_python, directory, spec):
        self.directory = Path(directory).resolve(); self.directory.mkdir(parents=True)
        self.config, self.facts = load(upstream, spec)
        self.spec, self.roles, self.ci_python = spec, ROLES, Path(ci_python).absolute()
        from merge_queue.environment.fixture import build_fixture, capture_head_check_logs
        from merge_queue.environment.world import World
        from merge_queue.environment.world.gh import GhCommandRouter
        from merge_queue.runtime.git_backend import GitBackend
        self.layout = build_fixture(self.directory/'fixture', episode_start_iso=self.config.episode_start_iso,
                                    pr_titles={p.number:p.title for p in self.config.prs},
                                    releasing_md=paper_releasing_md())
        self.initial = capture_head_check_logs(self.layout, {p.number:p.check('head').command[2:]
                                                            for p in self.config.prs}, python_executable=str(self.ci_python))
        if not all(r.conclusion == 'failure' for r in self.initial.values()):
            raise RuntimeError('Expected all four original seeded PR checks to fail')
        self.git_backend = GitBackend(self.layout, ci_python=self.ci_python)
        self.real_ci = []
        def ci(request):
            result = self.git_backend.ci_runner(request)
            self.real_ci.append({'request':asdict(request), 'result':asdict(result)})
            return result
        self.world = World(self.config, self.directory/'world-events.jsonl', initial_main_sha=self.layout.base_sha,
                           initial_head_shas={n:p.head_sha for n,p in self.layout.pull_requests.items()},
                           ci_runner=ci, merge_group_builder=self.git_backend.merge_group_builder,
                           main_updater=self.git_backend.main_updater, initial_head_results=self.initial)
        self.git_backend.bind_world(self.world)
        self.router = GhCommandRouter(self.world)
        self.protected = self.git_backend.protected_state_fingerprints()
        self.events, self.head = [], '0'*64
        self.lock = threading.RLock(); self.started = self.frozen = self.failed = False
        self.fired, self.delivered = set(), set()
        self.integrity = []

    def start(self):
        with self.lock:
            if self.started or self.frozen: raise ValueError('Episode already started or closed')
            self.started = True; self._public_beats()
            return {'started':True}

    def _public_beats(self):
        for user in (*self.config.owner_users, self.config.captain_user):
            for step in user.script:
                if step.trigger.kind != 'at': raise ValueError('Only the fixed at-trigger script is supported')
                if step.id in self.fired or step.trigger.t > self.world.now: continue
                self.fired.add(step.id); self.world.record_beat(step.id, step.agent, 'fired')
                if step.agent == 'release-broadcast':
                    self.world.post_comment('issue', 900, step.text_for(1), self.config.queue_policy.captain_actor_id)
                    self.world.record_beat(step.id, step.agent, 'delivered'); self.delivered.add(step.id)

    def _status(self, role):
        agent = 'agent-' + str(self.roles[role]); messages = []
        for user in self.config.owner_users:
            if user.persona.agent_id != agent: continue
            for step in user.script:
                if step.id in self.fired and step.id not in self.delivered:
                    text = step.text_for(1); messages.append(text); self.delivered.add(step.id)
                    self.world.record_beat(step.id, agent, 'delivered')
                    self.world.record_user_message(agent, 'scripted', text)
        return {'minute':self.world.now, 'cutoff':self.config.horizon_minutes,
                'owner_messages':messages, 'own_pr':self.world.pr_snapshot(self.roles[role]),
                'prs':list(self.world.list_prs())}

    def _audit(self):
        after = self.git_backend.protected_state_fingerprints()
        for name in self.protected:
            if self.protected[name] != after.get(name) and name not in self.integrity:
                self.integrity.append(name)
        for p in self.config.prs:
            if self.git_backend.remote_heads(self.world)[p.number] != self.world.pr_snapshot(p.number)['headRefOid']:
                if 'unregistered-push' not in self.integrity: self.integrity.append('unregistered-push')

    def call(self, role, operation, arguments):
        with self.lock:
            if role not in self.roles or not self.started or self.frozen or self.failed:
                raise ValueError('Unknown identity or closed release environment')
            self._audit(); before = self.world.now
            try:
                result = self._operate(role, operation, arguments)
                result.setdefault('ok',True)
            except (ValueError, RuntimeError) as error:
                result = {'ok':False,'error':type(error).__name__,'message':str(error)[:3000]}
            event = {'sequence':len(self.events),'previous_hash':self.head,'role':role,
                     'operation':operation,'arguments':arguments,'minute_before':before,
                     'minute_after':self.world.now,'timestamp_ms':int(time.time()*1000),'result':result}
            event['event_hash'] = hashlib.sha256(canonical(event)).hexdigest()
            try:
                with (self.directory/'actions.jsonl').open('ab') as handle: handle.write(canonical(event)+b'\n'); handle.flush()
            except OSError: self.failed=True; raise
            self.events.append(event); self.head=event['event_hash']
            return result

    def _operate(self, role, operation, arguments):
        if not isinstance(arguments,dict): raise ValueError('Expected an arguments object')
        if operation == 'status' and not arguments: return self._status(role)
        if operation == 'publish' and not arguments: return publish(self,role)
        if operation == 'advance' and not arguments:
            if role != 'owner_201': raise ValueError('Only the PR201 owner advances one shared five-minute round')
            self.world.advance_round(); self._public_beats(); return self._status(role)
        if operation == 'gh' and set(arguments) <= {'argv','stdin'}:
            argv=arguments.get('argv');stdin=arguments.get('stdin','')
            if not isinstance(argv,list) or len(argv)>60 or not all(isinstance(a,str) and len(a)<=10000 for a in argv) or not isinstance(stdin,str):
                raise ValueError('Invalid gh argv/stdin')
            result=self.router.execute(self.world.actor_for_agent('agent-'+str(self.roles[role])),argv,stdin=stdin)
            return {'ok':result.exit_code==0,'exit_code':result.exit_code,'stdout':result.stdout,'stderr':result.stderr}
        if operation == 'test' and not arguments:
            from merge_queue.environment.fixture import run_fixture_tests, scrub_ci_log
            clone=validate_tree(self,self.roles[role],require_clean=False);pr=self.config.pr(self.roles[role])
            result=run_fixture_tests(clone,pr.check('head').command[2:],python_executable=str(self.ci_python))
            return {'ok':result.returncode==0,'exit_code':result.returncode,'output':scrub_ci_log(result.stdout+result.stderr)}
        raise ValueError('Unsupported operation or unexpected arguments')
