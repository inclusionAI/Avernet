"""Runtime decorator; the composition root supplies the local workspace resolver."""
from adapters.local.direct_chat import answer as direct_answer


class CodingRuntime:
    def __init__(self, delegate, environment, resolve_workspaces, output):
        self.delegate, self.environment = delegate, environment
        self.resolve_workspaces, self.output = resolve_workspaces, output
        self.metadata = delegate.metadata
        self.workspaces = {}
        self.frozen = False

    def prepare(self):
        self.environment.preflight()
        self.delegate.prepare()
        self.workspaces = self.resolve_workspaces()
        if set(self.workspaces) == {'solo'}:
            # One model workspace, matching the Solo developer profile.
            self.workspaces = {'developer': self.workspaces['solo']}
        self.environment.prepare(self.workspaces)
        if self.metadata.get('strategy') == 'peer_to_peer':
            for workspace in self.workspaces.values():
                (workspace / '.coding/exports').mkdir()
        self.metadata['coding_source_copies'] = len(self.workspaces)
        self.metadata['coding'] = {'base_commit': self.environment.manifest['base_commit'],
                                   'asset_manifest_sha256': self.environment.manifest_sha,
                                   'python_version': self.environment.metadata['python_version'],
                                   'mode': 'native; separate copies; message-only collaboration; post-run merge'}

    def submit(self, prompt, entry_member):
        return self.delegate.submit(prompt, entry_member)

    def poll(self, timeout):
        return self.delegate.poll(timeout)

    def quiesce(self, reason):
        result = self.delegate.quiesce(reason)
        if 'peer_cutoff_ms' in self.metadata and result.get('evidence_stable') is True:
            from adapters.local.peer import check_trees
            roots = [workspace / name for workspace in self.workspaces.values()
                     for name in ('repo/src', '.coding/exports')]
            check_trees(result, roots, self.metadata['peer_cutoff_ms'])
        self.frozen = result.get('evidence_stable') is True
        return result

    def collect(self):
        evidence = self.delegate.collect()
        session = evidence['session']
        formal = ('peer_cutoff_ms' in self.metadata if self.metadata.get('strategy') == 'peer_to_peer'
                  else bool(direct_answer(session)) if self.metadata.get('strategy') == 'a2a'
                  else bool(session.get('status') == 'completed' and session.get('output')
                            and not session.get('error_message')))
        self.output.progress('冻结本人代码与提交；多人执行自动合并后验收全部功能')
        code = self.environment.capture(self.workspaces, self.output.artifacts, self.frozen, formal)
        evidence['summary']['coding_evidence_complete'] = code['complete']
        evidence['summary']['coding_verification'] = {
            role: {feature: result['passed'] for feature, result in results.items()}
            for role, results in code['verification'].items()}
        return evidence

    def release(self):
        return self.delegate.release()
