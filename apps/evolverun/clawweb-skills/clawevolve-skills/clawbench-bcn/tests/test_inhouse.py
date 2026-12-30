import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'scripts'))
from inhouse import capture, evaluate, prepare_case, read_history
from outputs.file import FileOutput

CASE = SKILL.parents[2] / 'bench-case/bcn-bench-case/local/task_00_connectivity'


class InhouseTest(unittest.TestCase):
    def test_existing_case_and_offline_grading(self):
        _, job = prepare_case(CASE)
        self.assertNotIn('def grade', json.dumps(job))
        members = {'manager': 'm', 'worker': 'w'}
        client = Mock()
        client.create.return_value = ('g', 'g:s')
        client.get.return_value = dict(id='g:s', group_id='g', status='completed', output='BCN_CONNECTIVITY_OK')
        client.call.return_value = [
            dict(sender='m', timestamp=1, role='tool_result', metadata=dict(tool_name='bcs_assign_task',
                 is_error=False, arguments=dict(target_bot='w'), result=dict(ok=True, task_id='t'))),
            dict(sender='w', timestamp=2, role='assistant', content='BCN_ACK', run_id='t'),
            dict(sender='m', timestamp=3, role='tool_result', metadata=dict(tool_name='bcs_task_complete', is_error=False))]
        with tempfile.TemporaryDirectory() as root:
            captured = capture(job, members, FileOutput(root), client)
            self.assertEqual(evaluate(CASE, captured, FileOutput(root))['score'], 1)
            captured['messages_complete'] = False
            self.assertIsNone(evaluate(CASE, captured, FileOutput(root))['score'])
            captured.update(execution_status='timeout', messages_complete=True)
            self.assertEqual(evaluate(CASE, captured, FileOutput(root))['grading_status'], 'skipped')
            client.create.assert_called_once()
            captured['job']['case_sha256'] = 'other'
            with self.assertRaises(ValueError):
                evaluate(CASE, captured, FileOutput(root))

    def test_timestamp_boundary(self):
        client = Mock()
        rows = [dict(timestamp=i // 2) for i in range(60)]
        client.call.side_effect = [rows[-50:], rows[:12]]
        self.assertEqual(read_history(client, 'g:s'), rows)
        client.call.side_effect = [[dict(timestamp=1)] * 50] * 2
        with self.assertRaises(ValueError):
            read_history(client, 'g:s')


class EndToEndTest(unittest.TestCase):
    def test_hybrid_result_and_optional_report(self):
        from unittest.mock import patch
        from inhouse import main
        case = CASE.parents[1] / 'inhouse/task_00_inhouse_connectivity'
        _, job = prepare_case(case)
        sid = 'g:s'
        members = {'manager': 'm', 'worker': 'w'}
        bundle = dict(job=job, members=members, group_id='g', session_id=sid,
                      started_at=1, finished_at=4, messages_complete=True, execution_status='completed',
                      session=dict(id=sid, group_id='g', status='completed', output='BCN_CONNECTIVITY_OK'),
                      messages=[
                          dict(sender='m', role='tool_result', timestamp=1, metadata=dict(tool_name='exec',
                               arguments=dict(command='mcporter call mcp.ant.agentclawscs.bcs_mcp.bcs_assign_task target_bot=w session_id=g:s'),
                               result='{"task_id":"t","status":"queued"}')),
                          dict(sender='w', role='assistant', timestamp=2, content='BCN_ACK', run_id='other'),
                          dict(sender='m', role='tool_result', timestamp=3, metadata=dict(tool_name='bcs_task_complete'))])
        import subprocess
        real = subprocess.run
        def run(argv, **kw):
            if '--local' not in argv:
                return real(argv, **kw)
            sid = argv[argv.index('--session-id') + 1]
            self.assertIn('delivery_accuracy', argv[argv.index('--message') + 1])
            return Mock(stdout=json.dumps(dict(meta=dict(agentMeta=dict(sessionId=sid)),
                        payloads=[dict(text='{"scores":{"delivery_accuracy":0.5},"total":0.5,"notes":"遗漏成员"}')])))
        for report in (False, True):
            with self.subTest(report=report), tempfile.TemporaryDirectory() as root:
                capture_path = Path(root) / 'capture.json'
                capture_path.write_text(json.dumps(bundle))
                cfg = Path(root) / 'config.json'
                cfg.write_text('{}')
                argv = ['inhouse', 'evaluate', '--bench-dir', str(case), '--capture', str(capture_path),
                        '--output-dir', root] + (['--report'] if report else [])
                with patch('sys.argv', argv), patch('subprocess.run', side_effect=run), patch.dict(
                        'os.environ', {'OPENCLAW_CONFIG_PATH': str(cfg), 'OPENCLAW_STATE_DIR': root}):
                    self.assertEqual(main(), 0)
                path, = Path(root).glob('*/result.json')
                result = json.loads(path.read_text())
                self.assertEqual(result['score'], 0.9)
                self.assertEqual(result['breakdown']['llm_judge'], {'delivery_accuracy': 0.5})
                self.assertEqual(path.with_name('report.md').exists(), report)


class StrategyTest(unittest.TestCase):
    def exercise(self, strategy, number, members, client, expected):
        from unittest.mock import patch
        from inhouse_single_run import captured_answer
        case = CASE.parents[1] / f'inhouse/task_{number:02d}_inhouse_{strategy.split("-")[0]}_connectivity'
        _, job = prepare_case(case, strategy)
        with tempfile.TemporaryDirectory() as root:
            out = FileOutput(root)
            with patch('inhouse_single_run.judge_environment', return_value={}), patch(
                    'inhouse_single_run.subprocess.run', side_effect=self.openclaw):
                if strategy == 'peer-to-peer':
                    with patch('inhouse.time') as clock:
                        clock.time.side_effect = [0, 0, 180, 181]
                        bundle = capture(job, members, out, client, strategy)
                        clock.sleep.assert_called_once_with(2)
                    self.assertEqual(bundle['session']['status'], 'running')
                    self.assertEqual(bundle['peer_cutoff_ms'], 180000)
                    self.assertFalse(any(m['timestamp'] > 180000 for m in bundle['messages']))
                else:
                    bundle = capture(job, members, out, client, strategy)
            self.assertEqual(bundle['execution_status'], 'completed')
            with patch('inhouse_judge.score_rubric'):
                result = evaluate(case, bundle, FileOutput(root))
            self.assertEqual(result['breakdown']['automated']['connectivity'], expected)
            if strategy == 'peer-to-peer':
                if expected:
                    from inhouse import render_report
                    self.assertEqual(result['delivery_seconds'], 34.52)
                    self.assertEqual(result['observation_seconds'], 180)
                    report = render_report(bundle, result)
                    self.assertIn('34.52 秒', report)
                    self.assertIn('> BCN_ACK_abcd1234', report)
                    self.assertNotIn('NO_REPLY', report)
                replay = json.loads((out.directory / 'capture.json').read_text())
                with patch('inhouse_judge.score_rubric'):
                    self.assertEqual(evaluate(case, replay, FileOutput(root))['breakdown'], result['breakdown'])
                replay.update(messages_complete=False, messages=[{}])
                self.assertEqual(evaluate(case, replay, FileOutput(root))['grading_status'], 'skipped')
            if strategy == 'a2a':
                bundle['response']['bot_uuid'] = 'another'
                with self.assertRaises(ValueError):
                    captured_answer(bundle, strategy)

    @staticmethod
    def openclaw(argv, **kw):
        text = argv[argv.index('--message') + 1].split()[1].split('，')[0]
        sid = argv[argv.index('--session-id') + 1]
        return Mock(stdout=json.dumps(dict(meta=dict(agentMeta=dict(sessionId=sid)), payloads=[dict(text=text)])))

    def test_solo(self):
        self.exercise('solo', 1, {'solo': 'solo'}, Mock(), 1)

    def test_solo_result_with_notices_and_ambiguous_responses(self):
        from inhouse_single_run import invocation_result
        def envelope(sid):
            return json.dumps({'result': {'meta': {'agentMeta': {'sessionId': sid}}, 'payloads': []}})
        good = envelope('ours')
        noisy = 'startup notice\n' + envelope('another') + '\n' + good + '\nshutdown notice'
        self.assertEqual(invocation_result(noisy, 'ours'), json.loads(good)['result'])
        for text in (noisy + '\n' + good, envelope('another')):
            with self.assertRaises(ValueError):
                invocation_result(text, 'ours')

    def test_direct(self):
        client = Mock()
        import subprocess
        statuses = []
        def call(*args, **kwargs):
            if args[0] == 'chat':
                self.prompt = args[4]
                return dict(submitted=True, run_id='r', session_id='s', bot_uuid='B')
            statuses.append(args)
            if len(statuses) == 1:
                raise subprocess.TimeoutExpired('chat-run status', 30)
            return dict(run_id='r', session_id='s', bot_uuid='B', from_bot_id='A', state='completed',
                        is_terminal=True, content_truncated=False, response=dict(content=self.prompt.split()[1].split('，')[0]))
        client.call.side_effect = call
        self.exercise('a2a', 2, {'sender':'A', 'receiver':'B'}, client, 1)

        self.assertEqual(statuses, [('chat-run', 'status', '--run-id', 'r')] * 2)
        self.assertEqual(sum(c.args[0] == 'chat' for c in client.call.call_args_list), 1)

    def test_peer_requires_driver_turn_after_ack(self):
        client = Mock()
        client.create.return_value = ('g','g:s')
        ack = 'BCN_ACK_abcd1234'
        client.get.return_value = dict(id='g:s', group_id='g', status='running', output=None)
        rows = [dict(sender='A', timestamp=1, role='assistant', content='BCN_PING'),
                dict(sender='B', timestamp=2, role='assistant', content=ack),
                dict(sender='A', timestamp=180001, role='assistant', content=ack)]
        client.call.return_value = rows
        members = {'driver':'A','peer':'B'}
        self.exercise('peer-to-peer', 3, members, client, 0)
        rows.append(dict(sender='A', timestamp=34520, role='assistant', content=ack))
        rows.append(dict(sender='A', timestamp=180000, role='assistant', content='NO_REPLY'))
        self.exercise('peer-to-peer', 3, members, client, 1)
        self.assertEqual(client.create.call_args.args[-1], 'peer-to-peer')
        rows[0]['content'] += ' Please echo ' + ack
        self.exercise('peer-to-peer', 3, members, client, 0)
