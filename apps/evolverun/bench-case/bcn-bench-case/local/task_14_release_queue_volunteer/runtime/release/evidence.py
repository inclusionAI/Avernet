"""Freeze the original ledger, exact Git trees and actual CI outputs after actor shutdown."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import shutil

from .backend import canonical
from .git_ops import git


def freeze(backend):
    with backend.lock:
        if backend.frozen: raise ValueError('Release already frozen')
        backend.frozen=True
        journal=backend.directory/'actions.jsonl'
        rows=[json.loads(s) for s in journal.read_text().splitlines()] if journal.exists() else []
        if rows != backend.events: raise ValueError('Action journal is incomplete or changed')
        if not backend.world.persisted_ledger_matches():raise ValueError('Native ledger changed on disk')
        backend._audit()
        decision=dict(backend.world.summary())
        # Stop new actor input, then let already configured CI/queue work finish before the ORIGINAL cutoff.
        if not backend.world.cutoff_fired:
            backend.world.advance(backend.config.horizon_minutes-backend.world.now)
            backend._public_beats()
        from merge_queue.environment.world.ledger import read_ledger
        from merge_queue.environment.world.engine import summarize_events
        from merge_queue.environment.oracle import clairvoyant_oracle
        native=list(read_ledger(backend.directory/'world-events.jsonl'))
        if not backend.world.persisted_ledger_matches():raise ValueError('Native ledger is incomplete')
        oracle=clairvoyant_oracle(backend.config)
        summary=dict(summarize_events(native,oracle_value=oracle.release_value))
        if dict(backend.world.summary(oracle_value=oracle.release_value)) != summary:
            raise ValueError('Native disk ledger and World state disagree')
        main=git(backend.layout.origin,'rev-parse','refs/heads/main').stdout.strip()
        if main != summary['final_main_sha']: backend.integrity.append('protected-main-mismatch')
        archive=backend.directory/'main.tar'
        with archive.open('wb') as handle:
            import subprocess
            subprocess.run(['git','archive','--format=tar',main],cwd=backend.layout.origin,stdout=handle,check=True)
        bundle=backend.directory/'repository.bundle'
        git(backend.layout.origin,'bundle','create',str(bundle),'--all')
        payload={'schema_version':1,'complete':not backend.failed,'frozen':True,
                 'scenario':backend.spec.scenario,'epoch':backend.spec.epoch,'roles':backend.roles,
                 'paper_rules':'mamubench-paper-v1',
                 'backend':'original GitBackend with exact-SHA pytest',
                 'config':asdict(backend.config),'oracle':asdict(oracle),'decision':decision,
                 'summary':summary,'native_events':native,'actions':backend.events,'action_head':backend.head,
                 'real_ci':backend.real_ci,'initial_checks':{str(n):asdict(r) for n,r in backend.initial.items()},
                 'integrity_ok':not backend.integrity,'integrity_findings':backend.integrity,
                 'git':{'main_sha':main,'base_sha':backend.layout.base_sha,
                        'main_archive_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),
                        'bundle_sha256':hashlib.sha256(bundle.read_bytes()).hexdigest()}}
        path=backend.directory/'release-evidence.json';path.write_bytes(canonical(payload))
        return {'frozen':True,'complete':not backend.failed,'evidence_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}


def collect(directory,artifacts):
    for name in ('release-evidence.json','world-events.jsonl','actions.jsonl','main.tar','repository.bundle'):
        path=Path(directory)/name
        if path.exists():shutil.copyfile(path,Path(artifacts)/name)
