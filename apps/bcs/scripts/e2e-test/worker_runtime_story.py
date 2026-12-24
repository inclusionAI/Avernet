#!/usr/bin/env python3
"""Black-box Worker process scenarios with a memory Store and SQLite archives.

This suite verifies behavior and in-process ownership takeover. The memory
Store is intentionally lost on restart; persistent-store acceptance is separate.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time


PRIVATE_RESULT = {'code': 'fixture-private-code', 'message': 'fixture-private-message'}


class Host:
    def __init__(self, binary, archive, log, *options):
        self.process = subprocess.Popen([str(binary), '--archive', str(archive), *options],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=log, text=True, bufsize=1)
        self.replies = queue.Queue()
        def read():
            try:
                for line in self.process.stdout:
                    self.replies.put(json.loads(line))
            except Exception as exc:
                self.replies.put(exc)
            finally:
                self.replies.put(EOFError('Worker companion exited'))
        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
        try:
            ready = self.read()
            assert ready == {'ready': True, 'store': 'memory_mock', 'archive': 'sqlite', 'durable_store': False}, ready
        except BaseException:
            # Construction owns the child as soon as Popen succeeds, including
            # a missing/malformed readiness frame before main receives Host.
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            self.close(False)
            raise

    def read(self):
        value = self.replies.get(timeout=60)
        if isinstance(value, Exception):
            raise value
        return value

    def call(self, op, *, error=None, allow_processor_errors=(), **fields):
        self.process.stdin.write(json.dumps({'op': op, **fields}) + '\n')
        self.process.stdin.flush()
        result = self.read()
        if error is not None:
            assert not result['ok'] and error in result['error'], result
            return result
        assert result['ok'], result
        if op == 'tick':
            allowed = {'risk_outcome_pending', *allow_processor_errors}
            assert set(result['value']['processor_errors']) <= allowed, result
        return result['value']

    def until(self, predicate, description):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.call('tick', count=5)
            if predicate():
                return
        raise AssertionError(description)

    def status(self, tid, status):
        def reached():
            snapshot = self.call('snapshot', tid=tid)
            actual = snapshot['content']['status']
            if actual in ('completed', 'failed', 'canceled', 'rejected'):
                assert actual == status, f'{tid} reached {actual}, not {status}; snapshot={snapshot}'
            return actual == status

        self.until(reached, f'{tid} did not reach {status}')

    def assert_start_reuses_checkpoint(self, sid):
        # Let the Processor finish the confirmed delivery and poll the restored watch.
        self.call('tick', count=10)
        ops = self.call('trace_worker_session', sid=sid)
        commit = ops.index('checkpoint.write')
        next_poll = ops.index('inbox.read', commit + 1)
        assert ops[commit + 1:next_poll] == [], ops

    def wait_for_processor_error(self, code):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            result = self.call('tick', count=5, allow_processor_errors=(code,))
            if code in result['processor_errors']:
                return
        raise AssertionError(f'Worker did not report {code}')

    def close(self, success):
        try:
            if self.process.poll() is None:
                try:
                    self.process.stdin.write('{"op":"quit"}\n')
                    self.process.stdin.flush()
                except BrokenPipeError:
                    pass
                self.process.wait(timeout=10)
            if success:
                assert self.process.returncode == 0, self.process.returncode
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.reader.join(timeout=2)
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
            self.process.stdout.close()


def document_story(h):
    def call(action, **fields):
        return h.call('storage', action=action, key='contract', **fields)
    assert call('read') is None
    assert call('paths', paths=['/missing']) is None
    assert 'Applied' in call('create', value={'a/b': [1, None, 3], 'object': {'old': 1}, 'scalar': 2})
    projected = call('paths', paths=['/a~1b/1', '/missing', '/object/old'])
    assert projected['values'] == [None, None, 1] and projected['present'] == [True, False, True]
    edits = [{'op': 'set', 'pointer': '/object/new', 'value': None},
             {'op': 'remove', 'pointer': '/object/old'},
             {'op': 'set', 'pointer': '/a~1b/0', 'value': 2},
             {'op': 'remove', 'pointer': '/a~1b/2'}]
    assert 'Applied' in call('patch', version=1, edits=edits)
    assert call('read') == {'version': 2, 'value': {'a/b': [2, None], 'object': {'new': None}, 'scalar': 2}}
    assert 'ConditionNotMet' in call('patch', version=1, edits=edits)
    stable = call('read')
    for pointer in ['/missing/x', '/scalar/x', '/a~1b/01', '/a~1b/-', '/object/absent']:
        call('patch', version=2, edits=[{'op': 'set', 'pointer': '/scalar', 'value': 9},
                                       {'op': 'remove', 'pointer': pointer}], error='invalid')
        assert call('read') == stable
    for pointer in ['bad', '/bad~2']:
        call('paths', paths=[pointer], error='invalid')
    call('patch', version=2, edits=[], error='invalid')
    call('patch', version=2, edits=[{'op': 'set', 'pointer': '', 'value': {}}], error='invalid')
    h.call('lose_next_reply')
    call('patch', version=2, edits=[{'op': 'set', 'pointer': '/scalar', 'value': 8}], error='unknown')
    assert call('read')['value']['scalar'] == 8


def run_wake_only(h, checks):
    def start(name, mode):
        sid = f's0001.wake-{name}'
        tid = sid + '.task'
        request = dict(sid=sid, tid=tid, id=tid + '.start', payload={'mode': mode})
        admission = h.call('admit', **request)
        assert admission.startswith('Accepted'), admission
        return tid

    def wait_for(tasks, status):
        pending = set(tasks)
        deadline = time.monotonic() + 15
        while pending and time.monotonic() < deadline:
            for tid in list(pending):
                actual = h.call('snapshot', tid=tid)['content']['status']
                if actual == status:
                    pending.remove(tid)
                else:
                    assert actual not in ('failed', 'completed', 'canceled', 'rejected'), (tid, actual)
            if pending:
                time.sleep(0.01)
        assert not pending, (status, pending)

    held = [start(index, 'hold') for index in range(8)]
    wait_for(held, 'working')
    fresh = [start(f'new-{index}', 'finish') for index in range(2)]
    wait_for(fresh, 'completed')
    for tid in fresh:
        assert h.call('archive', tid=tid)['result']['value'] == {'finished': True}
    for tid in held:
        h.call('cancel', sid=tid.removesuffix('.task'), tid=tid, id=tid + '.cancel')
    wait_for(held, 'canceled')
    checks.append('live_cold_wakes_under_scan_and_session_pressure')


def run(h, checks):
    from gateway_worker_story import run as gateway_run
    gateway_run(h, checks)
    document_story(h)
    checks.append('document_projection_atomic_patch_and_unknown')
    inbox = h.call('inbox_explicit_retries')
    assert inbox['confirmed'] == inbox['stored'] == ['1-100000', '1-100001'], inbox
    assert inbox['recovery'] == [
        'stream.append', 'stream.range', 'stream.range', 'stream.append', 'stream.range',
    ], inbox
    checks.append('inbox_collision_and_lost_reply')
    h.until(lambda: h.call('runtime')['ready'], 'Worker never became ready')
    for mode, size in [('finish', 12), ('append', 70_000)]:
        sid, tid = f's0001.{mode}', f's0001.{mode}.task'
        request = dict(sid=sid, tid=tid, id=sid + '.start', payload={'mode': mode, 'bytes': size})
        admitted = h.call('admit', **request)
        assert admitted.startswith('Accepted'), admitted
        first = h.call('snapshot', tid=tid)
        assert first['created_at'] > 0 and first['deadline'] - first['created_at'] == 60_000, first
        assert h.call('admit', **request).startswith('Duplicate')
        duplicate = h.call('snapshot', tid=tid)
        assert (duplicate['created_at'], duplicate['deadline']) == (first['created_at'], first['deadline'])
        h.status(tid, 'completed')
        saved = h.call('archive', tid=tid)
        assert saved is not None
        restored = h.call('restore', tid=tid)
        assert restored['kind'] == 'final' and restored['view']['tid'] == tid
        display = restored['view']['content']['snapshot']
        assert display['kind'] == 'inline'
        assert display['value'] == {'format_version': 1, 'units': [
            {'source': 'answer', 'artifact_id': 'answer', 'class': 'output',
             'completion': 'completed', 'content_format': 'json', 'content': 'x' * size}]}
        assert saved['result'] == {'kind': 'inline', 'value': {'finished': True}}
        consumed = h.call('checkpoint', sid=sid)['checkpoint']['consumed']
        calls = h.call('tick')['runner_calls']
        h.call('cancel', sid=sid, tid=tid, id=sid + '.late-cancel')
        h.until(lambda: h.call('checkpoint', sid=sid)['checkpoint']['consumed'] != consumed,
                'late cancel was not consumed')
        assert h.call('tick')['runner_calls'] == calls
        assert h.call('archive', tid=tid) == saved
        assert h.call('restore', tid=tid) == restored
        checks.append(f'{mode}_archive_restore_and_late_cancel')
    sid, tid = 's0001.cancel', 's0001.cancel.task'
    h.call('admit', sid=sid, tid=tid, id=sid + '.start', payload={'mode': 'hold'})
    h.status(tid, 'working')
    before = h.call('tick')['runner_calls']
    h.call('cancel', sid=sid, tid=tid, id=sid + '.cancel')
    h.status(tid, 'canceled')
    assert h.call('tick')['runner_calls'] == before
    checks.append('cancel_independent_of_runner')
    from worker_runtime_dispatch_story import run as run_dispatch
    run_dispatch(h, checks)
    # The test runner returns a decision for the wrong task.
    sid, tid = 's0001.invalid-decision', 's0001.invalid-decision.task'
    h.call('admit', sid=sid, tid=tid, id=sid + '.start', payload={'mode': 'invalid-decision'})
    h.status(tid, 'failed')
    assert h.call('archive', tid=tid)['result'] == {
        'kind': 'inline', 'value': {'code': 'RunnerInvalidDecision'}}
    new_tid = sid + '.next'
    h.call('admit', sid=sid, tid=new_tid, id=new_tid + '.start', payload={'mode': 'finish'})
    h.status(new_tid, 'completed')
    checks.append('invalid_runner_decision_fails_only_current_task')
    sid, tid = 's0001.private-failure', 's0001.private-failure.task'
    h.call('admit', sid=sid, tid=tid, id=sid + '.start',
           payload={'mode': 'fail', 'result': PRIVATE_RESULT})
    h.status(tid, 'failed')
    assert h.call('archive', tid=tid)['result'] == {'kind': 'inline', 'value': PRIVATE_RESULT}
    # Same Store instance, a new Worker incarnation: this is not process-restart
    # persistence. Explicit Store time advancement expires the old member lease.
    sid, tid = 's0001.takeover', 's0001.takeover.task'
    h.call('admit', sid=sid, tid=tid, id=sid + '.start', payload={'mode': 'hold'})
    h.status(tid, 'working')
    prior = h.call('checkpoint', sid=sid)
    activity = h.call('task_activity', tid=tid)
    assert activity['started'] == activity['finished'] > 0, activity
    assert activity['resident'] == activity['latest'] == 'running', activity
    assert activity['age_ms'] is not None, activity
    assert {'ckpt', 'inbox', 'task', 'ev'} <= set(activity['key_families']), activity
    h.call('stop_worker', index=0)
    h.call('advance_store_clock', millis=2000)
    h.call('trace_worker_session', sid=sid, start=True)
    h.call('add_worker', name='worker-b')
    h.call('cancel', sid=sid, tid=tid, id=sid + '.cancel-after-takeover')
    h.status(tid, 'canceled')
    recovered = h.call('trace_worker_session', sid=sid)
    # The new owner recovers the committed head before reading the pending Cancel.
    before_cancel = recovered[:recovered.index('inbox.read')]
    assert 'checkpoint.read' in before_cancel and 'checkpoint.write' not in before_cancel, recovered
    assert h.call('checkpoint', sid=sid)['owner'] != prior['owner']
    successor = h.call('task_activity', tid=tid)
    assert successor['recovery'] == ['discovered', 'acquired', 'resumed'], successor
    assert successor['resident'] is None and successor['latest'] == 'terminal_published', successor
    assert successor['started'] == successor['finished'] > 0, successor
    checks.append('memory_store_worker_takeover')
    sid, tid = 's0001.handoff', 's0001.handoff.task'
    h.call('trace_worker_session', sid=sid, start=True)
    h.call('admit', sid=sid, tid=tid, id=sid + '.start', payload={'mode': 'hold'})
    h.status(tid, 'working')
    h.assert_start_reuses_checkpoint(sid)
    before_handoff_calls = h.call('tick')['runner_calls']
    handoff = h.call('handoff')
    assert handoff['outcome'] == 'Drained', handoff
    assert handoff['owner'] == handoff['target'] != handoff['previous_owner'], handoff
    assert handoff['handoff_recorded'], handoff
    h.call('cancel', sid=sid, tid=tid, id=sid + '.cancel-after-handoff')
    h.status(tid, 'canceled')
    assert h.call('checkpoint', sid=sid)['owner']['instance'] == handoff['target']
    assert h.call('tick')['runner_calls'] == before_handoff_calls
    checks.append('graceful_handoff_preserves_pending_task')

    # Run last: the diagnostic intentionally leaves the input available for retry.
    sid, tid = 's0001.unsupported-format', 's0001.unsupported-format.task'
    h.call('admit', sid=sid, tid=tid, id=sid + '.start', payload={'mode': 'unsupported-format'})
    h.wait_for_processor_error('runner_unsupported_format')
    assert h.call('checkpoint', sid=sid)['checkpoint']['consumed'] is None
    assert h.call('snapshot', tid=tid)['content']['status'] == 'submitted'
    assert h.call('archive', tid=tid) is None
    new_tid = sid + '.next'
    admitted = h.call('admit', sid=sid, tid=new_tid, id=new_tid + '.start', payload={'mode': 'finish'})
    assert admitted.startswith('Accepted'), admitted
    checks.append('unsupported_runner_state_does_not_isolate_or_consume')


def assert_terminal_logs(log_path):
    contents = log_path.read_text(encoding='utf-8')
    assert all(value not in contents for value in PRIVATE_RESULT.values()), 'Worker logged a private result'
    events = [json.loads(line) for line in contents.splitlines() if line.startswith('{')]
    fields = [event['fields'] for event in events
              if event.get('level') == 'INFO'
              and event['fields'].get('message') == 'Worker task terminal checkpoint confirmed']
    for scenario, status, reason, steps in [
        ('finish', 'Completed', 'none', 1),
        ('cancel', 'Canceled', 'CanceledByUser', 1),
        ('invalid-decision', 'Failed', 'RunnerInvalidDecision', 1),
        ('private-failure', 'Failed', 'RunnerFailed', 1),
    ]:
        sid = f's0001.{scenario}'
        tid = sid + '.task'
        matching = [event for event in fields if event.get('tid') == tid]
        # Require one confirmed terminal event, including after the finish story's late Cancel.
        assert matching == [{'message': 'Worker task terminal checkpoint confirmed',
                             'tid': tid, 'sid': sid, 'status': status, 'reason': reason,
                             'steps': steps}], matching


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', required=True, type=Path)
    parser.add_argument('--report', required=True, type=Path)
    args = parser.parse_args()
    report = {'status': 'failed', 'store': 'memory_mock', 'archive': 'sqlite',
              'durable_store': False, 'checks': []}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report) + '\n')
    try:
        log_path = args.report.with_suffix('.log')
        with tempfile.TemporaryDirectory(prefix='worker-story-') as directory:
            with log_path.open('w') as log:
                from direct_worker_story import run as run_direct
                for scenario, database, flags in [(run, 'archive.db', []),
                                                  (run_wake_only, 'wake.db', ['--wake-only']),
                                                  (run_direct, 'direct.db', ['--direct'])]:
                    h = Host(args.binary.resolve(), Path(directory) / database, log, *flags)
                    passed = False
                    try:
                        scenario(h, report['checks'])
                        passed = True
                    finally:
                        h.close(passed)
        assert_terminal_logs(log_path)
        report['checks'].append('terminal_checkpoint_diagnostics_are_payload_free')
        report['status'] = 'passed'
    except Exception as exc:
        report['error'] = str(exc)
        raise
    finally:
        args.report.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
