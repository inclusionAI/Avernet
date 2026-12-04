import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from core.profile_loader import load_bench, validate_profile
from adapters.local.agents import LocalTeam
from adapters.local.bcn import BcnAdapter
from adapters.local.solo import SoloRuntime
from adapters.local.runtime import LocalRuntime
from adapters.local.evidence import collect_member
from core.grading import code_grade

CASES = ROOT.parents[2] / 'bench-case/bcn-bench-case'
QUOTE = CASES / 'task_03_quote_selection'


class StrategyTests(unittest.TestCase):
    def test_member_counts_and_legacy_default(self):
        self.assertEqual(len(load_bench(CASES / 'task_00_connectivity')[2]['bots']), 2)
        self.assertEqual(len(load_bench(QUOTE, 'solo', QUOTE / 'profiles-solo')[2]['bots']), 1)
        with self.assertRaises(ValueError):
            load_bench(QUOTE, 'solo')
        with self.assertRaises(ValueError):
            validate_profile(QUOTE / 'profiles-solo')

    def test_peer_creation_sends_goal_once_as_driver(self):
        client = BcnAdapter('cli', 'http://localhost', {})
        with patch.object(client, 'call', return_value='ID: g\nSession: g:s\n') as call:
            client.create({'a': 'A', 'b': 'B'}, 'goal', 'run', 'a', 'peer-to-peer')
        self.assertEqual(call.call_count, 1)
        self.assertIn('--driver', call.call_args.args)
        self.assertNotIn('--manager', call.call_args.args)

    def test_solo_config_excludes_default_capabilities(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            shutil.copytree(QUOTE / 'profiles-solo', source)
            skill = source / 'analyst/skills/business'
            skill.mkdir(parents=True)
            (skill / 'SKILL.md').write_text('---\nname: quote-review\n---\nReview quotes.')
            config = {'strategy': 'solo', 'repository': ROOT.parents[4], 'port_start': 35001,
                      'bcs_url': 'http://localhost:21000', 'plugin_path': Path('/unused'),
                      'model_data': {'models': {'providers': {}}, 'agents': {'defaults': {'model': 'test/model'}}}}
            with patch('adapters.local.agents.listening', return_value=False):
                team = LocalTeam(config, source, Path(directory) / 'run')
            profile, env = team.prepare(team.manifest['bots'][0], 35001)
            data = json.loads((profile / 'openclaw.json').read_text())
            self.assertFalse(data['plugins']['enabled'])
            self.assertEqual(data['channels'], {})
            self.assertEqual(data['agents']['list'][0]['skills'], ['quote-review'])
            self.assertFalse(any(key.startswith(('BCN_', 'BCS_')) for key in env))
            workspace = Path(data['agents']['defaults']['workspace'])
            self.assertFalse((workspace / 'skills/bcs-coordination').exists())

    def test_solo_result_with_trailing_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = SoloRuntime({}, None, None)
            runtime.log = Path(directory) / 'log'
            response = {'payloads': [{'text': 'answer'}],
                        'meta': {'agentMeta': {'sessionId': runtime.sid}, 'stopReason': 'stop'}}
            diagnostic = json.dumps({'payloads': [{'text': 'diagnostic'}]})
            runtime.proc = Mock()
            runtime.proc.poll.return_value = 0
            for envelope in [response, {'result': response}]:
                runtime.log.write_text(diagnostic + '\n' + json.dumps(envelope) + '\n[agent] ended\n')
                self.assertEqual(runtime.poll(1)['output'], 'answer')
            foreign = dict(response, meta={'agentMeta': {'sessionId': 'other'}})
            for documents in [[response, response], [foreign], [json.loads(diagnostic)]]:
                runtime.log.write_text('\n'.join(map(json.dumps, documents)))
                with self.assertRaises(ValueError):
                    runtime.poll(1)
            runtime.proc.poll.return_value = 1
            self.assertEqual(runtime.poll(1)['status'], 'failed')
            runtime.proc.poll.return_value = None
            self.assertEqual(runtime.poll(1)['status'], 'running')

    def test_group_completed_requires_nonempty_delivery(self):
        runtime = LocalRuntime.__new__(LocalRuntime)
        runtime.sid = 'session'
        runtime.client = Mock()
        for output, error, expected in [
            (None, None, 'failed'), ('', None, 'failed'), ({}, None, 'failed'),
            ({'summary': 'answer'}, None, 'completed'), ({'summary': 'answer'}, 'error', 'failed'),
        ]:
            with self.subTest(output=output, error=error):
                runtime.client.get.return_value = {'status': 'completed', 'output': output, 'error_message': error}
                state = runtime.poll(1)
                self.assertEqual(state['status'], expected)
                if expected == 'completed':
                    self.assertEqual(json.loads(state['output']), output)

    def test_collect_only_exact_solo_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sessions = root / 'agents/main/sessions'
            sessions.mkdir(parents=True)
            (sessions / 'sessions.json').write_text(json.dumps({'agent:main:main': {'sessionId': 'ours'}}))
            (sessions / 'ours.jsonl').write_text(json.dumps({
                'type': 'message', 'message': {'role': 'assistant', 'content': [],
                'usage': {'totalTokens': 10}}}) + '\n')
            (sessions / 'foreign.jsonl').write_text('invalid')
            item = collect_member(root, 'ours', root / 'archive')
            self.assertTrue(item['evidence_complete'])
            self.assertEqual(item['total_tokens'], 10)

    def test_quote_judge_checks_choice_not_mentions(self):
        case = load_bench(QUOTE)[0]
        with tempfile.TemporaryDirectory() as directory:
            final = Path(directory) / 'final.md'
            final.write_text(json.dumps({'supplier': '青禾', 'total_price': 9600, 'delivery_days': 6}))
            self.assertTrue(all(v == 1 for v in code_grade(case, directory, 5, []).values()))
            final.write_text(json.dumps({'supplier': '远帆', 'total_price': 8800, 'delivery_days': 10,
                                         'reason': '青禾 9600 6天'}))
            self.assertTrue(all(v == 0 for v in code_grade(case, directory, 5, []).values()))

    def test_quote_summary_forms_match_solo(self):
        case = load_bench(QUOTE)[0]
        answer = {'supplier': '青禾', 'total_price': 9600, 'delivery_days': 6, 'reason': '满足约束'}
        with tempfile.TemporaryDirectory() as directory:
            for delivery in [answer, dict(answer, summary='已核对'), {'summary': answer},
                             {'summary': json.dumps(answer)}]:
                with self.subTest(delivery=delivery):
                    (Path(directory) / 'final.md').write_text(json.dumps(delivery))
                    self.assertEqual(code_grade(case, directory, 5, []),
                                     {'selection': 1, 'price': 1, 'delivery': 1})

    def test_peer_roundtrip_requires_successful_route_results(self):
        case = load_bench(CASES / 'task_04_peer_connectivity', 'peer-to-peer')[0]
        data = {'run': {'entry_member': 'a', 'members': {'a': 'A', 'b': 'B'},
                        'member_names': {'a': 'A-name', 'b': 'B-name'}},
                'result': {'group_messages_complete': True}, 'messages': []}
        for sender, receiver, stamp in [('A', 'B', 1), ('B', 'A', 2)]:
            data['messages'].append({'sender': sender, 'role': 'tool_result', 'timestamp': stamp,
                'metadata': {'tool_name': 'bcs_route', 'is_error': False,
                             'result': {'ok': True, 'captured': True,
                                        'resolved': [{'value': receiver}]}}})
        data['messages'].append({'sender': 'B', 'role': 'assistant', 'timestamp': 3, 'content': 'BCN_PEER_ACK'})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / 'final.md').write_text('BCN_PEER_OK')
            def grade():
                (path / 'bcn-evidence.json').write_text(json.dumps(data))
                return code_grade(case, directory, 5, [])
            self.assertEqual(grade()['roundtrip'], 1)
            # Group logs can persist the reply before the return-route tool result.
            data['messages'][1]['timestamp'] = 4
            self.assertEqual(grade()['roundtrip'], 1)
            data['messages'][-1]['timestamp'] = 0
            self.assertEqual(grade()['roundtrip'], 0)
            data['messages'][-1]['timestamp'] = 3
            data['messages'][0]['metadata']['result']['ok'] = False
            self.assertEqual(grade()['roundtrip'], 0)


if __name__ == '__main__':
    unittest.main()
