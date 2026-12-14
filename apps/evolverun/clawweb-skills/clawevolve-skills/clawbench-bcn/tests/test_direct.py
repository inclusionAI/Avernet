import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from adapters.local import direct_chat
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
