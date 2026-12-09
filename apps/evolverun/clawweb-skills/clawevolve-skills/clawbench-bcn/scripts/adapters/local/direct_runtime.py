"""Local BCS direct-chat experiment. Each submission is owned by the entry bot."""
import hashlib
import json
import subprocess
import time

from core.transcript import build_transcript
from . import direct_chat
from .runtime import LocalRuntime
from .bcn import BcnAdapter
from .evidence import collect_member


class DirectRuntime(LocalRuntime):
    def __init__(self, config, source, output):
        super().__init__(config, source, output)
        self.directory = output.directory / 'direct'
        self.directory.mkdir()
        self.root_call = None
        self.runner_client = None
        self.calls = []
        self.drained = False
        self.window_closed_runs = set()

    def prepare(self):
        super().prepare()
        identity = self.output.directory / 'runner-identity'
        identity.mkdir(mode=0o700)
        env = {k: v for k, v in self.team.env.items() if not k.startswith(('BCN_', 'BCS_'))}
        env.update(BOT_DATA_DIR=str(identity), BCS_IGNORE_CREDENTIALS='1')
        self.runner_client = BcnAdapter(self.client.binary, self.client.url, env)
        self.runner_client.call('connect', '--bot-id', 'bench-runner-' + self.output.run_id, as_json=False)
        self.runner_client.call('onboard', '--name', 'bench-runner-' + self.output.run_id,
                                '--summary', 'Local evaluation caller', as_json=False)
        self.metadata['runner_bot'] = json.loads((identity / '.bcs/session.json').read_text())['bot_uuid']

    def submit(self, prompt, entry_member):
        members = self.metadata['members']
        entry = members[entry_member]
        peers = {alias: bot for alias, bot in members.items() if alias != entry_member}
        direct_chat.save(self.directory / 'settings', {
            'entry': entry, 'peers': peers, 'binary': self.client.binary, 'url': self.client.url,
            'deadline': time.time() + self.config['execution_timeout_seconds'],
        })
        self.metadata.update(entry_member=entry_member, submission_status='uncertain')
        self.root_call = direct_chat.submit(self.directory, self.runner_client, self.metadata['runner_bot'], entry, prompt)
        self.sid = self.root_call['session_id']
        self.metadata.update(group_id=None, session_id=self.sid, root_chat_run_id=self.root_call['run_id'],
                             submission_status='confirmed')
        return {'session_id': self.sid, 'group_id': None}

    def poll(self, timeout):
        try:
            data = direct_chat.status(self.directory, self.runner_client, self.root_call, timeout)
        except subprocess.TimeoutExpired:
            raise TimeoutError('BCS direct status timed out') from None
        self.session = dict(data, completed_at=data.get('completed_at_ms'))
        state = data['state']
        text = direct_chat.answer(data)
        if state in ('pending', 'submitted', 'running') and not data.get('is_terminal'):
            state = 'running'
        elif state == 'cancelled':
            state = 'cancelled'
        else:
            state = 'completed' if text else 'failed'
        return {'status': state, 'output': text, 'session': self.session}

    def observe_admission_window(self, window):
        """Only the business service's gate receipts identify expected deadline denials."""
        self.window_closed_runs = set(window['window_closed_runs'])

    def drain(self):
        # Close admission under the same lock used to persist every submission.
        with direct_chat.locked(self.directory):
            (self.directory / 'closed').touch()
        self.calls = []
        complete = True
        for path in sorted(self.directory.glob('*.json')):
            call = json.loads(path.read_text())
            self.calls.append(call)
            client = self.client if call.get('call_id') else self.runner_client
            try:
                state = direct_chat.status(self.directory, client, call)
                if not state.get('is_terminal'):
                    client.call('chat-run', 'cancel', '--run-id', call['run_id'], timeout=5)
                deadline = time.monotonic() + 5
                while True:
                    call['status'] = state
                    if self.root_call and call.get('run_id') == self.root_call['run_id']:
                        self.session = dict(state, completed_at=state.get('completed_at_ms'))
                    if direct_chat.is_settled(state):
                        break
                    if time.monotonic() >= deadline:
                        complete = False
                        break
                    time.sleep(.2)
                    state = direct_chat.status(self.directory, client, call)
            except (KeyError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
                complete = False
        self.drained = complete and self.metadata.get('submission_status') != 'uncertain'

    def quiesce(self, reason):
        try:
            self.drain()
        finally:
            boundary = super().quiesce(reason)
        return {**boundary, 'direct_runs_stopped': self.drained,
                'evidence_stable': self.drained and self.stopped}

    def release(self):
        try:
            if not self.drained:
                self.drain()
        finally:
            result = super().release()
        return {**result, 'direct_runs_stopped': self.drained,
                'resources_released': result['resources_released'] and self.drained}

    def collect(self):
        if not self.root_call:
            return {'summary': {'evidence_complete': False}}
        consultations = [c for c in self.calls if c.get('call_id')]
        self.session['consultations'] = consultations
        self.metadata['consultation_count'] = len(consultations)
        members, events = {}, []
        for alias, bot in self.metadata['members'].items():
            sessions = {c['session_id'] for c in self.calls if c['target'] == bot and c.get('session_id')
                        and f"{alias}:{c.get('run_id')}" not in self.window_closed_runs}
            archives = []
            for sid in sessions:
                folder = hashlib.sha256(sid.encode()).hexdigest()[:16]
                archive = collect_member(self.team.root / 'profiles' / self.team.mapping[alias],
                                         sid.lower(), self.output.evidence / alias / folder)
                archives.append(archive)
                for filename in archive['files']:
                    with open(filename, encoding='utf-8') as stream:
                        for line in stream:
                            event = json.loads(line)
                            if event.get('type') == 'message':
                                events.append(dict(event, sender=bot, direct_session_id=sid))
            complete = all(a['evidence_complete'] for a in archives)
            usage = all(a['usage_complete'] for a in archives)
            members[alias] = {
                'invoked': bool(sessions), 'files': [f for a in archives for f in a['files']],
                'evidence_complete': complete, 'usage_complete': usage,
                'total_tokens': sum(a['total_tokens'] for a in archives) if usage else None,
                'tool_calls': sum(a['tool_calls'] for a in archives) if complete else None}
        def total(key):
            values = [m[key] for m in members.values()]
            return sum(values) if all(v is not None for v in values) else None
        transcript = build_transcript(events, self.sid)
        received = {}
        for event in transcript:
            message = event['message']
            if (event.get('sender') == self.root_call['target'] and event.get('direct_session_id') == self.sid
                    and message['role'] == 'toolResult' and message.get('toolName') == 'bench_consult'
                    and not message.get('isError') and isinstance(message.get('details'), dict)):
                received[message.get('toolCallId')] = message['details']
        for call in consultations:
            result = direct_chat.answer(call.get('status', {}))
            receipt = received.get(call['call_id'], {})
            call['reply_received'] = bool(result and receipt.get('answer') == result
                                          and receipt.get('run_id') == call.get('run_id'))
        self.metadata['consultation_replies_received'] = sum(c['reply_received'] for c in consultations)
        return {'messages': [], 'session': self.session, 'transcript': transcript,
                'summary': {'evidence_complete': all(m['evidence_complete'] for m in members.values()),
                            'usage_complete': all(m['usage_complete'] for m in members.values()),
                            'member_evidence': members, 'evidence_origin': 'real',
                            'total_tokens': total('total_tokens'), 'tool_calls': total('tool_calls')}}
