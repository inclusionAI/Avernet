import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from adapters.local import direct_chat
from adapters.local.agents import LocalTeam
from adapters.local.direct_runtime import DirectRuntime
from core.grading import code_grade
from core.profile_loader import load_bench

CASES = ROOT.parents[2] / 'bench-case/bcn-bench-case/local'


class DirectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.client = Mock()
        self.client.call.return_value = dict(submitted=True, bot_uuid='expert', session_id='sid', run_id='id')

    def test_consultation_uses_stable_session_from_first_request(self):
        def ack(*args):
            return dict(submitted=True, bot_uuid='expert', session_id=args[-1], run_id='id')

        self.client.call.side_effect = ack
        for _ in range(2):
            direct_chat.submit(self.directory, self.client, 'entry', 'expert', 'question', 'tool-id')
        first, second = self.client.call.call_args_list
        self.assertRegex(first.args[-1], r'^bench-direct:[0-9a-f]{64}$')
        self.assertEqual(first.args[-2:], ('--session-id', second.args[-1]))
        self.assertEqual(second.args[-2:], first.args[-2:])

    def test_unknown_admission_never_replayed_or_declared_clean(self):
        self.client.call.side_effect = RuntimeError('lost ack')
        with self.assertRaises(RuntimeError):
            direct_chat.submit(self.directory, self.client, 'entry', 'expert', 'question')
        with self.assertRaises(RuntimeError):
            direct_chat.submit(self.directory, self.client, 'entry', 'expert', 'question')
        self.assertEqual(self.client.call.call_count, 1)
        runtime = self.runtime()
        runtime.drain()
        self.assertFalse(runtime.drained)

    def runtime(self):
        runtime = DirectRuntime.__new__(DirectRuntime)
        runtime.directory, runtime.client, runtime.metadata = self.directory, self.client, {}
        runtime.runner_client = self.client
        runtime.root_call = dict(run_id='id', session_id='sid', sender='entry', target='expert')
        return runtime

    def status(self):
        return dict(run_id='id', session_id='sid', bot_uuid='expert', from_bot_id='entry',
                    state='completed', is_terminal=True, content_truncated=False, response={'content': 'OK'})

    def test_poll_requires_root_identity_and_valid_complete_content(self):
        runtime = self.runtime()
        self.client.call.return_value = self.status()
        self.assertEqual(runtime.poll(1)['output'], 'OK')
        for updates in [dict(content_truncated=True), dict(error_message='error'),
                        dict(response={'content': ' '}), dict(state='unknown'), dict(is_terminal=False)]:
            # Each case is a separate run; a verified terminal response is cached.
            with self.subTest(updates=updates), tempfile.TemporaryDirectory() as raw:
                runtime.directory = Path(raw)
                self.client.call.return_value = {**self.status(), **updates}
                self.assertEqual(runtime.poll(1)['status'], 'failed')
        with tempfile.TemporaryDirectory() as raw:
            runtime.directory = Path(raw)
            self.client.call.return_value = {**self.status(), 'run_id': 'child'}
            with self.assertRaises(ValueError):
                runtime.poll(1)

    def test_cancel_then_confirm_and_close_admissions(self):
        runtime = self.runtime()
        direct_chat.save(self.directory / 'call.json', runtime.root_call)
        self.client.call.side_effect = [{**self.status(), 'state': 'running', 'is_terminal': False},
                                        {}, {**self.status(), 'state': 'cancelled'}]
        runtime.drain()
        self.assertTrue(runtime.drained)
        self.assertEqual(self.client.call.call_args_list[1].args, ('chat-run', 'cancel', '--run-id', 'id'))
        with self.assertRaises(RuntimeError):
            direct_chat.submit(self.directory, self.client, 'entry', 'expert', 'late question')

    def test_connectivity_grade_requires_same_reply_before_final(self):
        case, _, _ = load_bench(CASES / 'task_05_a2a_connectivity', 'a2a')
        answer = 'ACK-000abcde'
        call = dict(sender='L', target='E', call_id='tool', run_id='child',
                    status={'state': 'completed', 'response': {'content': answer}})
        (self.directory / 'bcn-evidence.json').write_text(json.dumps({
            'session': {'session_id': 'root', 'consultations': [call]},
            'run': {'members': {'lead': 'L', 'expert': 'E'}}}))
        (self.directory / 'final.md').write_text(answer)
        sent = dict(role='assistant', content=[dict(name='bench_consult', id='tool')])
        receipt = dict(role='toolResult', content=[], toolCallId='tool', details=dict(answer=answer, run_id='child'))
        final = dict(role='assistant', content=[dict(type='text', text=answer)])
        for sequence, score in [([sent, receipt, final], 1), ([sent, final], 0),
                                ([sent, final, receipt], 0), ([sent, {**receipt, 'toolCallId': 'other'}, final], 0)]:
            events = [dict(sender='L', direct_session_id='root', message=m) for m in sequence]
            self.assertEqual(code_grade(case, self.directory, 5, events), {'roundtrip': score})

    def test_all_peers_have_tool_and_unmodified_profiles(self):
        source = CASES / 'task_19_a2a_chain' / 'profiles'
        config = dict(strategy='a2a', repository=ROOT.parents[4], port_start=35001,
                      bcs_url='http://localhost:21000', plugin_path='/unused',
                      model_data={'models': {}, 'agents': {'defaults': {'model': 'test/model'}}})
        with patch('adapters.local.agents.listening', return_value=False):
            team = LocalTeam(config, source, self.directory / 'run')
        for bot, port in zip(team.manifest['bots'], team.ports):
            profile, env = team.prepare(bot, port)
            data = json.loads((profile / 'openclaw.json').read_text())
            tool = data['plugins']['entries']['bench-direct']['config']
            self.assertIn('bench_consult', data['tools']['allow'])
            self.assertEqual(tool['profile'], str(profile.resolve()))
            self.assertEqual({p['alias'] for p in tool['peers']}, set(team.mapping) - {bot['profile']})
            self.assertEqual((Path(env['OPENCLAW_WORKSPACE_DIR']) / 'AGENTS.md').read_bytes(),
                             (source / bot['source'] / 'AGENTS.md').read_bytes())

    def test_broker_uses_own_identity_and_only_known_peers(self):
        direct_chat.save(self.directory / 'settings', dict(members={'a': 'A', 'b': 'B', 'c': 'C'},
                         binary='cli', url='local', deadline=time.time()+60))
        (self.directory / '.bcs').mkdir()
        direct_chat.save(self.directory / '.bcs/session.json', dict(bot_uuid='B'))
        with patch.dict(os.environ, BOT_DATA_DIR=str(self.directory)), \
                patch.object(direct_chat, 'submit', return_value={'run_id': 'r'}) as submit, \
                patch.object(direct_chat, 'status', return_value=self.status()):
            for alias in ('b', 'unknown'):
                with self.assertRaises(ValueError):
                    direct_chat.consult(self.directory, 'tool', alias, 'question')
            self.assertEqual(direct_chat.consult(self.directory, 'tool', 'c', 'question')['answer'], 'OK')
            self.assertEqual(submit.call_count, 1)
            self.assertEqual(submit.call_args.args[2:4], ('B', 'C'))

    def test_wait_graph_blocks_only_active_cycles(self):
        calls = [dict(sender=a, target=b, run_id=a + b, call_id='tool')
                 for a, b in [('A', 'B'), ('B', 'C'), ('A', 'D')]]
        for call in calls:
            direct_chat.save(self.directory / (call['run_id'] + '.json'), call)
        with self.assertRaises(ValueError):
            direct_chat.submit(self.directory, self.client, 'C', 'A', 'loop', 'new')
        self.client.call.assert_not_called()
        direct_chat.check_wait_cycle(self.directory, calls, 'D', 'C')
        self.client.call.return_value = dict(self.status(), run_id='BC', from_bot_id='B', bot_uuid='C')
        direct_chat.status(self.directory, self.client, dict(calls[1], session_id='sid'))
        direct_chat.check_wait_cycle(self.directory, calls, 'C', 'A')

    def test_drain_uses_broker_for_child_cancel(self):
        runtime = self.runtime()
        broker = Mock()
        runtime.senders = {'B': broker}
        direct_chat.save(self.directory / 'child.json', dict(runtime.root_call, sender='B', call_id='tool'))
        state = dict(self.status(), from_bot_id='B')
        broker.call.side_effect = [dict(state, is_terminal=False, state='running'), {}, dict(state, state='cancelled')]
        runtime.drain()
        self.assertTrue(runtime.drained)
        self.client.call.assert_not_called()
        self.assertEqual(broker.call.call_args_list[1].args, ('chat-run', 'cancel', '--run-id', 'id'))

    def test_chain_requires_both_receipts_in_correct_sessions(self):
        case = load_bench(CASES / 'task_19_a2a_chain', 'a2a')[0]
        answer = 'ACK-000abcde'
        calls = [dict(sender='A', target='B', call_id='same', run_id='ab', session_id='ab', reply_received=True),
                 dict(sender='B', target='C', call_id='same', run_id='bc', session_id='bc', reply_received=True)]
        evidence = dict(run=dict(members=dict(lead='A', broker='B', issuer='C')),
                        session=dict(session_id='root', consultations=calls))
        (self.directory / 'bcn-evidence.json').write_text(json.dumps(evidence))
        (self.directory / 'final.md').write_text(answer)
        def event(sender, sid, run):
            return dict(sender=sender, direct_session_id=sid, message=dict(
                role='toolResult', toolName='bench_consult', toolCallId='same',
                details=dict(run_id=run, answer=answer)))
        outer = event('A', 'root', 'ab')
        inner = event('B', 'ab', 'bc')
        for events, score in [([inner, outer], 1), ([outer, inner], 0), ([outer], 0), ([inner], 0),
                              ([event('B', 'other', 'bc'), outer], 0),
                              ([event('B', 'ab', 'ab'), outer], 0)]:
            self.assertEqual(code_grade(case, self.directory, 5, events), {'chain': score})
