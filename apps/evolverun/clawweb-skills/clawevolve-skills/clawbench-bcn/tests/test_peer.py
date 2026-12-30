"""Free group collection is independent of native Session completion."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from adapters.local.peer import PeerObserver, session_state, handoffs_settled
from core.peer import freeze, peer_delivery, peer_timing
from core.runner import run
from outputs.file import FileOutput


class PeerTests(unittest.TestCase):
    def test_gateway_requires_exact_completed_turn(self):
        team = Mock(root=Path('/test'), mapping={'x': 'profile'}, config={'openclaw': 'openclaw'}, env={})
        row = dict(key='agent:main:bcs:g:s', updatedAt=8, hasActiveRun=False, status='running', startedAt=1)
        with patch('adapters.local.peer.subprocess.run') as call:
            def active(sid='g:s'):
                call.return_value.stdout = json.dumps({'sessions': [row]})
                return session_state(team, 'x', sid, 2)[0]
            self.assertTrue(active())
            row.update(status='done')
            with self.assertRaises(ValueError):
                active()
            row.update(endedAt=7)
            self.assertFalse(active())
            with self.assertRaises(ValueError):
                active('g:foreign')
            row.update(hasActiveRun=True)
            self.assertTrue(active())

    def test_idle_recheck_resets_on_handoff_or_missing_status(self):
        observer = PeerObserver()
        team = Mock(mapping={'a': 'x', 'b': 'y'})
        state = {'a': (False, (1, 2, 3))}
        with patch('adapters.local.peer.session_state', side_effect=lambda team, a, *_: state[a]), \
                patch('adapters.local.peer.time.monotonic') as clock:
            def check(now, seq=1):
                clock.return_value = now
                return observer.idle(team, 'g:s', seq, 3)
            self.assertFalse(check(0))
            state['b'] = (False, (1, 2, 3))
            self.assertFalse(check(20))
            state['b'] = (True, None)
            self.assertFalse(check(40))
            state['b'] = (False, (4, 5, 6))
            self.assertFalse(check(60))
            self.assertFalse(check(71, 2))
            self.assertTrue(check(81, 2))

    def test_pending_handoff_blocks_early_collection(self):
        result = dict(ok=True, captured=True, resolved=[dict(type='bot', value='b')])
        rows = [dict(role='tool_result', timestamp=5, metadata=dict(tool_name='bcs_route', result=result))]
        self.assertFalse(handoffs_settled(rows, {'b': 4}, 's'))
        self.assertTrue(handoffs_settled(rows, {'b': 6}, 's'))

    def test_scope_and_cutoff(self):
        rows = [dict(timestamp=10, role='assistant', sender='A', content='answer'),
                dict(timestamp=11, role='assistant', sender='B', content='other'),
                dict(timestamp=12, role='tool_result', sender='A', content='tool'),
                dict(timestamp=13, role='assistant', sender='A', content='late')]
        info = dict(entry_member='lead', members={'lead': 'A'})
        self.assertEqual(peer_delivery(freeze(rows[::-1], 's', 12), info)['text'], 'answer')
        self.assertIsNone(peer_delivery([], info))
        with self.assertRaises(ValueError):
            freeze([dict(rows[0], session_id='foreign')], 's', 12)

    def test_silent_turns_do_not_replace_the_answer_or_extend_delivery_time(self):
        info = dict(entry_member='driver', members={'driver': 'A'})
        silent = dict(sender='A', role='assistant', timestamp=49150, content=' NO_REPLY\n')
        answer = dict(silent, timestamp=35520, content='BCN_ACK_K7m9P2nQ')
        delivery = peer_delivery([answer, silent], info)
        self.assertEqual(delivery['text'], answer['content'])
        self.assertEqual(peer_timing(delivery, 1000, 181000),
                         dict(delivery_seconds=34.52, observation_seconds=180))
        self.assertIsNone(peer_delivery([silent], info))
        self.assertIsNone(peer_timing(delivery, 40000, 181000)['delivery_seconds'])
        self.assertEqual(peer_delivery([dict(answer, content='explain NO_REPLY')], info)['text'], 'explain NO_REPLY')

    def test_window_without_answer_is_gradable_only_with_complete_evidence(self):
        case = dict(meta=dict(id='test', timeout_seconds=1, grading_type='automated'),
                    entry_member='lead', sections={'Prompt': 'task'},
                    code="def grade(transcript, workspace): return {'answer': 0}")
        for complete in (True, False):
            runtime = Mock(metadata=dict(strategy='peer_to_peer', entry_member='lead', members={'lead':'A'}))
            runtime.submit.return_value = dict(session_id='g:s', group_id='g')
            native = dict(session_id='g:s', status='running', output=None)
            runtime.poll.return_value = dict(status='running', session=native)
            runtime.quiesce.return_value = dict(evidence_stable=True)
            runtime.release.return_value = dict(resources_released=True)
            runtime.collect.return_value = dict(session=native, messages=[], summary=dict(evidence_complete=complete))
            with tempfile.TemporaryDirectory() as tmp, patch('core.runner.time.monotonic', side_effect=[0, 0, 2, 2]):
                output = FileOutput(tmp)
                result = run(case, runtime, output)
                self.assertEqual(result['peer_close_reason'], 'window')
                self.assertIsNone(result['delivery_seconds'])
                self.assertEqual(result['observation_seconds'], 1)
                self.assertEqual(result['score'], 0 if complete else None)
                self.assertEqual(result['grading_status'], 'completed' if complete else 'skipped')
                self.assertEqual(json.loads((output.evidence / 'session.json').read_text()), native)

    def test_business_cases_read_frozen_peer_delivery(self):
        from core.case_loader import load_case
        cases = Path(__file__).resolve().parents[4] / 'bench-case/bcn-bench-case/local'
        members = {'lead': 'A', 'peer': 'B'}
        run_info = dict(strategy='peer_to_peer', session_id='s', entry_member='lead',
                        members=members, member_names=members)
        result = dict(evidence_complete=True, evidence_stable=True, group_messages_complete=True,
                      peer_cutoff_ms=123, peer_delivery=dict(text='answer'))
        evidence = dict(messages=[], session=dict(id='s', status='running', output=None),
                        run=run_info, result=result)
        for n in range(7, 19):
            with self.subTest(task=n):
                path, = cases.glob(f'task_{n:02d}_*/case.md')
                namespace = {}
                exec(load_case(path)['code'], namespace)
                context = namespace['native_context'](evidence, list(members), 'lead')
                self.assertEqual((context['cutoff'], context['output']), (123, 'answer'))
                self.assertIsNone(evidence['session']['output'])

    def test_local_archive_excludes_late_events_and_usage(self):
        from adapters.local.evidence import collect_member
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'agents/main/sessions'
            folder.mkdir(parents=True)
            (folder / 'sessions.json').write_text(json.dumps({'agent:s': {'sessionId': 'test'}}))
            rows = [dict(type='message', timestamp=t, message=dict(role='assistant', usage=dict(totalTokens=t)))
                    for t in (5, 10)]
            (folder / 'test.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
            evidence = collect_member(root, 's', root / 'archive', cutoff_ms=6)
            self.assertEqual(json.loads(Path(evidence['files'][0]).read_text()), rows[0])
            self.assertEqual(evidence['total_tokens'], 5)
