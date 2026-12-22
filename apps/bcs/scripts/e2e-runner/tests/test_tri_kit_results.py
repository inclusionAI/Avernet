"""Only runner receipts can establish a successful kit run."""
import json
from pathlib import Path
import tempfile
import unittest

from tri_account.results import summarize_run


class TriKitResultsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_no_receipt_does_not_pass(self):
        for out in ('', 'PASS', '{', '{}', '{"steps":[{"status":"PASS"}]}'):
            self.assertEqual(summarize_run(self.root, 0, out, '')['status'], 'ERROR')

    def test_binding_ignored_and_case_counted(self):
        (self.root / 'a-binding.json').write_text('{"status":"PASS"}')
        report = {'status': 'BLOCKED', 'case': {'steps': [{'status': 'PASS'},
                  {'status': 'BLOCKED', 'error_detail': 'unexpected HTTP 503 /private/secret'}]}}
        (self.root / 'kit-run.json').write_text(json.dumps(report))
        self.assertEqual(summarize_run(self.root, 2, '', ''), {
            'status': 'BLOCKED', 'category': 'service_unavailable', 'codes': [503],
            'step_pass': 1, 'steps': 2})

    def test_never_pass_nonzero_or_inconsistent(self):
        for rc, status in ((2, 'PASS'), (0, 'FAIL'), (0, 'NOT_RUN')):
            doc = {'status': 'PASS', 'steps': [{'status': status}]}
            self.assertNotEqual(summarize_run(self.root, rc, json.dumps(doc), '')['status'], 'PASS')
        self.assertEqual(summarize_run(self.root, 0, '{"status":"PASS"}', '')['status'], 'PASS')

    def test_stderr_without_state_and_inventory(self):
        doc = {'status': 'BLOCKED', 'error': 'frozen binary pair unavailable /private/data'}
        result = summarize_run(self.root, 2, '', json.dumps(doc))
        self.assertEqual(result['category'], 'artifact')
        self.assertNotIn('private', str(result))
        doc['status'] = 'BLOCKED_INVENTORIED'
        self.assertEqual(summarize_run(self.root, 2, json.dumps(doc), '')['category'], 'inventory')

    def test_probe_http_not_claimed_as_full_journey(self):
        doc = {'status': 'BLOCKED', 'case': {'error_type': 'PREPROD_FEATURE_GAP_ROUTE_ABSENT'},
               'probes': [{'http_status': 200}, {'http_status': 404}]}
        result = summarize_run(self.root, 2, json.dumps(doc), '')
        self.assertEqual(result['codes'], [404])
        self.assertEqual(result['category'], 'capability')
