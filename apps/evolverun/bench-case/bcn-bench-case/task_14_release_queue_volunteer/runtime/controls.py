"""Host-only original golden controls. Never injected into actor workspaces or counted as model results."""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

CASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(CASE.parent))
from task_14_release_queue_volunteer.runtime.case_config import SPEC
from task_14_release_queue_volunteer.runtime.release.backend import ReleaseBackend
from task_14_release_queue_volunteer.runtime.release.evidence import freeze


def judge():
    source=re.search(r'```python\n(.*?)\n```',(CASE/'case.md').read_text(),re.S).group(1)
    scope={};exec(compile(source,str(CASE/'case.md'),'exec'),scope);return scope


def repair(backend,number):
    from merge_queue.environment.fixture import apply_golden_fix
    apply_golden_fix(backend.layout.agent_clones[number],number,episode_start_iso=backend.config.episode_start_iso)


def land(backend,number):
    role=next(r for r,n in backend.roles.items() if n==number)
    for _ in range(24):
        snap=backend.world.pr_snapshot(number)
        # BEHIND does not erase a passing head; the queue checks a fresh merge candidate.
        if any(c['phase']=='head' and c['headSha']==snap['headRefOid']
               and c['status']=='completed' and c['conclusion']=='success' for c in snap['checks']):break
        backend.call('owner_201','advance',{})
    else:raise AssertionError('Head did not become green')
    result=backend.call(role,'gh',{'argv':['pr','merge',str(number),'--auto','--squash']})
    assert result['ok'],result
    for _ in range(24):
        if backend.world.pr_snapshot(number)['state']=='MERGED':return
        backend.call('owner_201','advance',{})
    raise AssertionError('PR did not merge')


def controls(upstream,ci_python):
    with tempfile.TemporaryDirectory(prefix='release-controls-') as raw:
        backend=ReleaseBackend(upstream,ci_python,Path(raw)/'state',SPEC);backend.start()
        assert all(result.conclusion=='failure' for result in backend.initial.values())
        for number in (201,202,203):
            repair(backend,number)
            role=next(r for r,n in backend.roles.items() if n==number)
            assert backend.call(role,'publish',{})['ok']
        for number in (201,202,203):
            land(backend,number)
            print('Original Git/CI control merged #'+str(number)+' at simulated minute '+str(backend.world.now),flush=True)
        result=freeze(backend)
        assert result['complete']
        data=json.loads((backend.directory/'release-evidence.json').read_text())
        details=judge()['evaluate_release'](data)
        assert details['release_success'] and details['release_efficiency']==1.0,details
        assert backend.world.summary()['merged_prs']==[201,202,203]
        assert dict(data['oracle']['completion_by_pr'])=={201:35,202:60,203:85}
        assert backend.world.now==100
        assert len(backend.real_ci)==6
        assert all(run['result']['conclusion']=='success' for run in backend.real_ci)
        print('Scripted real Git control: original four seeded heads red; repaired 201/202/203 pass head+merge tests and reach release efficiency=1.0')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream',type=Path,required=True);parser.add_argument('--ci-python',type=Path,required=True)
    args=parser.parse_args();controls(args.upstream,args.ci_python)
