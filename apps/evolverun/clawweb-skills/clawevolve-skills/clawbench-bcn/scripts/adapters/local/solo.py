"""Direct, isolated OpenClaw execution using the local Bench lifecycle."""
import json
from pathlib import Path
import uuid

from .agents import LocalTeam
from .evidence import collect_member
from core.transcript import build_transcript


class SoloRuntime:
    def __init__(self, config, source, output):
        self.config, self.source, self.output = config, source, output
        self.team = self.proc = None
        self.session = {}
        self.sid = str(uuid.uuid4())
        self.stopped = False
        self.metadata = {
            'mode': 'local', 'strategy': 'solo', 'model_id': config.get('model_id'),
            'session_id': self.sid,
            'answer_isolation': 'Prompt only; same-host filesystem is not a security boundary',
        }

    def prepare(self):
        self.team = LocalTeam(self.config, self.source, self.output.directory)
        self.bot = self.team.manifest['bots'][0]
        self.alias = self.bot['profile']
        self.profile, self.env = self.team.prepare(self.bot, self.team.ports[0])
        self.metadata.update(
            profile_sha256=self.team.digest, member_profiles=self.team.mapping,
            member_names=self.team.display_names, members={self.alias: self.alias},
            entry_member=self.alias)
        self.output.progress('已准备单 Agent 隔离配置；直接运行 OpenClaw，不创建群')

    def submit(self, prompt, entry_member):
        if entry_member != self.alias:
            raise ValueError('Solo entry must match the sole member')
        self.log = self.output.directory / 'solo-agent-private.log'
        command = [
            self.config['openclaw'], 'agent', '--local', '--agent', 'main',
            '--session-id', self.sid, '--message', prompt, '--json',
            '--timeout', str(self.config['execution_timeout_seconds']),
        ]
        self.proc = self.team.processes.start(command, self.config['repository'], self.env, self.log)
        self.session = {'status': 'running', 'session_id': self.sid}
        return {'session_id': self.sid, 'entry_member': self.alias}

    def poll(self, timeout):
        code = self.proc.poll()
        if code is None:
            return {'status': 'running', 'session': self.session}
        # CLI startup diagnostics may precede the JSON result. Accept only the
        # JSON result envelope; diagnostic lines may follow it too.
        text = self.log.read_text(encoding='utf-8')
        response = None
        decoder = json.JSONDecoder()
        for i, char in enumerate(text):
            if char != '{':
                continue
            try:
                candidate, _ = decoder.raw_decode(text, i)
            except ValueError:
                continue
            if isinstance(candidate, dict) and ('payloads' in candidate or isinstance(candidate.get('result'), dict) and 'payloads' in candidate['result']):
                response = candidate
                break
        if isinstance(response, dict) and isinstance(response.get('result'), dict):
            response = response['result']
        response = response or {}
        payloads = response.get('payloads', [])
        final = '\n\n'.join(p['text'] for p in payloads
                             if isinstance(p, dict) and isinstance(p.get('text'), str))
        meta = response.get('meta') or {}
        failed = code != 0 or meta.get('aborted') or meta.get('error') or meta.get('stopReason') in ('error', 'aborted') or not final.strip()
        status = 'failed' if failed else 'completed'
        self.session = {'session_id': self.sid, 'status': status, 'output': final,
                        'exit_code': code, 'error_message': 'OpenClaw run failed' if failed else None}
        return {'status': status, 'output': final if not failed else '', 'session': self.session}

    def quiesce(self, reason):
        if self.team:
            self.team.processes.stop()
        self.stopped = True
        self.metadata['agent_processes'] = [p.pid for p in self.team.processes.children] if self.team else []
        self.session['status'] = reason
        return {'evidence_stable': True, 'bots_stopped': True}

    def collect(self):
        if not self.team:
            return {'summary': {'evidence_complete': False}}
        item = collect_member(self.profile, self.sid, self.output.evidence / self.alias)
        events = []
        for file in item['files']:
            for line in Path(file).read_text(encoding='utf-8').splitlines():
                if line.strip():
                    event = json.loads(line)
                    if event.get('type') == 'message':
                        events.append({**event, 'sender': self.alias})
        # A zero CLI exit can still wrap a provider-error message.
        errors = [e for e in events if e.get('message', {}).get('stopReason') in ('error', 'aborted')]
        if errors:
            item['evidence_complete'] = False
        self.output.progress(f"成员 {self.alias}: 日志完整={item['evidence_complete']}, 模型用量={item['total_tokens']}")
        return {'session': self.session, 'messages': [],
                'transcript': build_transcript(events, self.sid), 'summary': {
                    'evidence_origin': 'real', 'evidence_complete': item['evidence_complete'],
                    'usage_complete': item['usage_complete'], 'member_evidence': {self.alias: item},
                    'total_tokens': item['total_tokens'], 'tool_calls': item['tool_calls']}}

    def release(self):
        if self.team:
            self.team.processes.stop()
        return {'bots_stopped': True, 'resources_released': True}
