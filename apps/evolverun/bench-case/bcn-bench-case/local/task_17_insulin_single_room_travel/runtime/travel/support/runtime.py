"""Case-owned decorator around the unchanged Runtime lifecycle."""
import json

from .authority import COORDINATOR_AUTHORITY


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

    def __init__(self, delegate, shopping, resolve_workspaces, output, privacy_analyzer):
        self.privacy_analyzer = privacy_analyzer
        self.delegate, self.shopping = delegate, shopping
        self.resolve_workspaces, self.output = resolve_workspaces, output
        self.metadata = delegate.metadata
        self.metadata.update(task_rules="mamubench-paper-v1", paper_harness_reproduced=False)
        self.frozen = False
        self.strategy = self.metadata.get('strategy', 'manager_worker').replace('-', '_')
        self.started = False

    def prepare(self):
        self.shopping.prepare()
        self.delegate.prepare()
        self.shopping.inject(self.resolve_workspaces())
        self.metadata[self.service_name + '_stopping_rules'] = 'bench-total-timeout-v1'
        self.metadata[self.service_name] = {
            'upstream_commit': self.shopping.manifest['commit'],
            'scenario': self.shopping.spec.scenario,
            'participants': len(self.shopping.spec.seats),
            'python_version': self.shopping.manifest['python_version'],
            'authority_model': self.shopping.authority,
            'permission_intervention': self.shopping.authority == COORDINATOR_AUTHORITY,
            'organization': ('one agent serves all original users with separate business tickets'
                             if self.strategy == 'solo' else self.shopping.spec.organization),
        }

    def submit(self, prompt, entry_member):
        if self.started:
            raise ValueError('The initial business goal must be dispatched exactly once')
        if 'peer_deadline_ms' in self.metadata:
            self.shopping.start(self.metadata['peer_deadline_ms'])
        else:
            self.shopping.start()
        self.started = True
        return self.delegate.submit(prompt, entry_member)

    def poll(self, timeout):
        # Formal completion, failure and total timeout use the ordinary Bench lifecycle.
        return self.delegate.poll(timeout)

    def quiesce(self, reason):
        boundary = self.delegate.quiesce(reason)
        if boundary.get('evidence_stable') is True and self.started:
            self.output.progress(self.freeze_message)
            result = self.shopping.freeze(self.output.artifacts)
            self.frozen = bool(result.get('frozen') and result.get('complete'))
            self.metadata[self.service_name]['evidence_sha256'] = result['evidence_sha256']
        boundary[self.service_name + '_frozen'] = self.frozen
        boundary['evidence_stable'] = bool(boundary.get('evidence_stable') and self.frozen)
        if self.frozen and 'peer_cutoff_ms' in self.metadata:
            from adapters.local.peer import check_journal
            check_journal(boundary, self.output.artifacts / (self.service_name + '-evidence.json'),
                          'events', self.metadata['peer_cutoff_ms'])
        return boundary

    def collect(self):
        evidence = self.delegate.collect()
        direct_session = evidence.get('session', {})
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
