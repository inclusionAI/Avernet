"""Compose the existing Runtime lifecycle with the owned Git/CI release environment."""


class ReleaseRuntime:
    def __init__(self,delegate,release,workspaces,output):
        self.delegate,self.release_env,self.workspaces,self.output=delegate,release,workspaces,output
        self.metadata=delegate.metadata;self.frozen=False
        self.metadata.update(task_rules="mamubench-paper-v1", paper_harness_reproduced=False)
    def prepare(self):
        self.release_env.prepare();self.delegate.prepare()
        workspaces=self.workspaces();self.release_env.inject(workspaces)
        from .backend import canonical
        import hashlib
        self.metadata['release_queue']={'scenario':self.release_env.spec.scenario,'epoch':self.release_env.spec.epoch,
                                        'commit':self.release_env.manifest['commit'],'participants':4,
                                        'source_fingerprint_sha256':hashlib.sha256(canonical(self.release_env.fingerprint)).hexdigest(),
                                        'requesters':'verbatim original script; no model voicer',
                                        'organization':('native BCN Chat peers; original PR permissions and PR201 clock ticket'
                                                        if self.metadata.get('strategy')=='peer_to_peer' else
                                                        'entry-to-owner BCS direct chat; original PR permissions and PR201 clock ticket'
                                                        if self.metadata.get('strategy')=='a2a' else
                                                        'one agent serves four original PR owners with separate clones and tickets'
                                                        if set(workspaces)=={'solo'} else
                                                        'independent manager coordinates four PR owner workers; PR 201 executes requested clock steps'
                                                        if 'coordinator' in workspaces else 'PR 201 owner coordinates three peer owners')}
    def submit(self,prompt,entry_member):
        if 'peer_deadline_ms' in self.metadata:
            self.release_env.start(self.metadata['peer_deadline_ms'])
        else:
            self.release_env.start()
        return self.delegate.submit(prompt,entry_member)
    def poll(self,timeout):return self.delegate.poll(timeout)
    def quiesce(self,reason):
        boundary=self.delegate.quiesce(reason)
        if boundary.get('evidence_stable') is True:
            self.output.progress('停止后冻结 Git、原 CI 队列与发布账本')
            result=self.release_env.freeze(self.output.artifacts)
            self.frozen=bool(result.get('frozen') and result.get('complete'))
            self.metadata['release_queue']['evidence_sha256']=result['evidence_sha256']
        boundary.update(release_frozen=self.frozen,evidence_stable=bool(boundary.get('evidence_stable') and self.frozen))
        if self.frozen and 'peer_cutoff_ms' in self.metadata:
            from adapters.local.peer import check_journal
            check_journal(boundary, self.output.artifacts / 'release-evidence.json', 'actions',
                          self.metadata['peer_cutoff_ms'])
        return boundary
    def collect(self):return self.delegate.collect()
    def release(self):
        try:result=self.delegate.release()
        finally:owned=self.release_env.release()
        result.update(owned)
        result['resources_released']=bool(result.get('resources_released') and owned['release_service_stopped'])
        return result
