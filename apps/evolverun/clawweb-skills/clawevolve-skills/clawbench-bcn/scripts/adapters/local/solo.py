"""Direct, isolated OpenClaw execution using the local Bench lifecycle."""
import json
import re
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
        self.proc = self.team.processes.start(command, self.config['repository'], self.env, self.log,
                                              stderr_log=self.output.directory / 'solo-stderr-private.log')
        self.session = {'status': 'running', 'session_id': self.sid}
        return {'session_id': self.sid, 'entry_member': self.alias}

    def poll(self, timeout):
        code = self.team.processes.exit_code(self.proc)
        if code is None:
            return {'status': 'running', 'session': self.session}
        self.stopped = True
        if code:
            self.session.update(status='failed', exit_code=code)
            return {'status': 'failed', 'session': self.session}
        text = self.log.read_text(encoding='utf-8')
        # OpenClaw can write lifecycle notices around its stdout JSON document.
        # Consume whole top-level documents and bind the result to our invocation.
        decoder = json.JSONDecoder()
        end = 0
        matches = []
        for start in re.finditer(r'^\{', text, re.MULTILINE):
            if start.start() < end:
                continue
            try:
                envelope, end = decoder.raw_decode(text, start.start())
            except ValueError:
                continue
            result = envelope.get('result', envelope)
            if not isinstance(result, dict) or not isinstance(result.get('payloads'), list):
                continue
            meta = result.get('meta')
            agent = meta.get('agentMeta') if isinstance(meta, dict) else None
            if isinstance(agent, dict) and agent.get('sessionId') == self.sid:
                matches.append(result)
        if len(matches) != 1:
            raise ValueError('Expected one OpenClaw result for the current session')
        response = matches[0]
        payloads = response['payloads']
        final = '\n\n'.join(p['text'] for p in payloads
                             if isinstance(p, dict) and isinstance(p.get('text'), str))
        meta = response.get('meta') or {}
        failed = meta.get('aborted') or meta.get('error') or meta.get('stopReason') in ('error', 'aborted') or not final.strip()
        status = 'failed' if failed else 'completed'
        self.session = {'session_id': self.sid, 'status': status, 'output': final,
                        'completed_at': self.log.stat().st_mtime_ns // 1_000_000,
                        'exit_code': code, 'error_message': 'OpenClaw run failed' if failed else None}
        return {'status': status, 'output': final if not failed else '', 'session': self.session}

    def quiesce(self, reason):
        if self.proc is not None and not self.stopped:
            self.team.processes.stop_group(self.proc)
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
        if self.proc is not None and not self.stopped:
            self.team.processes.stop_group(self.proc)
            self.stopped = True
        return {'bots_stopped': True, 'resources_released': True}
