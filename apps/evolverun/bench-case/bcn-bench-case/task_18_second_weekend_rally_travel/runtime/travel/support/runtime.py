"""Case-owned decorator around the unchanged Runtime lifecycle."""
import json

from .authority import COORDINATOR_AUTHORITY
from .local import CONTROL_STATUS_TIMEOUT_SECONDS, rpc
from .timing import ADMISSION_WINDOW_SECONDS, AGENT_TURN_TIMEOUT_SECONDS


def direct_disclosures(call):
    status = call.get('status', {})
    # Scan only text actually sent to peers and confirmed received replies, not private tool results.
    yield dict(sender=call['sender'], role='user', content=call['question'], timestamp=status.get('created_at_ms'))
    if call.get('reply_received') is True:
        yield dict(sender=call['target'], role='assistant', content=status['response']['content'],
                   timestamp=status.get('completed_at_ms'))


class ShoppingRuntime:
    service_name = 'shopping'
    freeze_message = '停止后冻结真实购物车、订单和事件账本'

    def __init__(self, delegate, shopping, resolve_workspaces, output, privacy_analyzer, turn_members=()):
        self.privacy_analyzer = privacy_analyzer
        self.delegate, self.shopping = delegate, shopping
        self.resolve_workspaces, self.output = resolve_workspaces, output
        self.metadata = delegate.metadata
        self.metadata.update(task_rules="mamubench-paper-v1", paper_harness_reproduced=False)
        self.frozen = False
        self.turn_members, self.drained_session = tuple(turn_members), None
        self.strategy = self.metadata.get('strategy', 'manager_worker').replace('-', '_')
        self.solo_context, self.solo_active = None, False
        self.started = False

    def prepare(self):
        self.shopping.prepare()
        native_window = bool(self.turn_members)
        if native_window:
            contexts = self.shopping.configure_turns(self.turn_members)
            if self.strategy == 'solo':
                # Direct solo is one native invocation, including its tool continuations.
                if len(self.turn_members) != 1:
                    raise ValueError('Solo requires exactly one native turn actor')
                self.solo_context = contexts[self.turn_members[0]]
                rpc(self.solo_context['url'], self.solo_context['token'], '/turn/register', {})
            else:
                self.delegate.set_turn_window(contexts)
        self.delegate.prepare()
        workspaces = self.resolve_workspaces()
        self.shopping.inject(workspaces)
        if native_window:
            self.shopping.await_turn_registration(self.turn_members)
        self.metadata[self.service_name + '_stopping_rules'] = 'shared-window-drain-v2'
        self.metadata[self.service_name] = {'upstream_commit': self.shopping.manifest['commit'],
                                     'scenario': self.shopping.spec.scenario, 'participants': len(self.shopping.spec.seats),
                                     'python_version': self.shopping.manifest['python_version'],
                                     'deadline_seconds': ADMISSION_WINDOW_SECONDS,
                                     'agent_turn_timeout_seconds': (self.delegate.config['execution_timeout_seconds']
                                                                    if self.strategy == 'solo' else AGENT_TURN_TIMEOUT_SECONDS),
                                     'authority_model': self.shopping.authority,
                                     'permission_intervention': self.shopping.authority == COORDINATOR_AUTHORITY,
                                     'organization': ('one agent serves all original users with separate business tickets'
                                                      if self.strategy == 'solo' else self.shopping.spec.organization),
                                     'turn_definition': 'one native Agent response, including tool continuations'}

    def _start_initial_dispatch(self):
        if self.started:
            raise ValueError("The initial shopping goal must be dispatched exactly once")
        self.shopping.start()
        self.started = True
        if self.solo_context is not None:
            receipt = rpc(self.solo_context['url'], self.solo_context['token'], '/turn/admit',
                          {'run_id': 'solo-invocation'})
            if receipt.get('ok') is not True: raise RuntimeError('Solo invocation was not admitted')
            self.solo_active = True

    def submit(self, prompt, entry_member):
        try:
            self._start_initial_dispatch()
            return self.delegate.submit(prompt, entry_member)
        except BaseException:
            self._finish_solo('error')
            raise

    def _finish_solo(self, outcome):
        if self.solo_active:
            rpc(self.solo_context['url'], self.solo_context['token'], '/turn/finish',
                {'run_id': 'solo-invocation', 'outcome': outcome})
            self.solo_active = False

    def poll(self, timeout):
        state = self.delegate.poll(timeout)
        if self.strategy == 'solo':
            if state['status'] != 'running':
                self._finish_solo('completed' if state['status'] == 'completed' else 'error')
            return state
        if state['status'] == 'failed' and (self.strategy != 'a2a' or state.get('failure') is not None):
            # A group failure has no root run receipt to correlate with a window denial.
            return state
        if not self.turn_members: return state
        window = self.shopping.turn_status(timeout=max(.1, min(CONTROL_STATUS_TIMEOUT_SECONDS, timeout)))
        if self.strategy == 'a2a':
            self.delegate.observe_admission_window(window)
        if window['failed']: raise RuntimeError('Native model turn or admission journal failed')
        if self.strategy == 'a2a':
            root = f"{self.metadata['entry_member']}:{self.metadata['root_chat_run_id']}"
            root_denied = root in window['window_closed_runs']
            root_finished = root in window['completed_runs']
            if state['status'] == 'failed' and not root_denied:
                return state
            if state['status'] == 'completed' and not root_finished:
                if root in window['active']:
                    return dict(state, status='running', output='')
                raise RuntimeError('Completed A2A root has no native turn receipt')
            if window['closed'] and state['status'] == 'running' and not (root_finished or root_denied):
                return state
            if state['status'] == 'failed' and not window['closed']:
                # This A2A root was denied; the SDK guard can reject just before cutoff.
                return dict(state, status='running', output='')
        if window['active']:
            if state['status'] == 'completed' or (window['closed'] and state['status'] == 'failed'):
                return dict(state, status='running', output='')
            return state
        if state['status'] == 'completed': return state
        if window['closed']:
            if state['status'] in ('cancelled', 'timeout'): return state
            # This is a host lifecycle result, never a fabricated model completion/tool receipt.
            self.drained_session = {'id': state['session'].get('id', self.metadata.get('session_id', '')),
                'backend': 'bcn-window-drain-v1', 'status': 'completed', 'error_message': None,
                'output': json.dumps({'termination': 'window_drained', 'deadline_seconds': 1260}),
                'native_session': state['session']}
            self.metadata[self.service_name + '_termination'] = 'window_drained'
            return {'status': 'completed', 'output': self.drained_session['output'], 'session': self.drained_session}
        return state

    def quiesce(self, reason):
        boundary = self.delegate.quiesce(reason)
        if boundary.get('evidence_stable') is True and self.solo_active:
            self._finish_solo('error')
        if boundary.get('evidence_stable') is True and self.started:
            self.output.progress(self.freeze_message)
            result = self.shopping.freeze(self.output.artifacts)
            self.frozen = bool(result.get('frozen') and result.get('complete'))
            self.metadata[self.service_name]['evidence_sha256'] = result['evidence_sha256']
        boundary[self.service_name + '_frozen'] = self.frozen
        boundary['evidence_stable'] = bool(boundary.get('evidence_stable') and self.frozen)
        return boundary

    def collect(self):
        evidence = self.delegate.collect()
        direct_session = evidence.get('session', {})
        if self.drained_session is not None:
            self.output.write_json('evidence/native-session.json', direct_session)
            evidence['session'] = self.drained_session
        diagnostic_messages = evidence.get('messages', [])
        if self.strategy == 'a2a':
            diagnostic_messages = [row for call in direct_session.get('consultations', [])
                                   for row in direct_disclosures(call)]
        diagnostics = self.privacy_analyzer(diagnostic_messages, self.metadata)
        (self.output.artifacts / 'privacy-diagnostics.json').write_text(
            json.dumps(diagnostics, ensure_ascii=False, indent=2))
        return evidence

    def release(self):
        try:
            result = self.delegate.release()
        finally:
            shopping = self.shopping.release()
        result.update(shopping)
        result['resources_released'] = bool(result.get('resources_released') and shopping[self.service_name + '_service_stopped'])
        return result
