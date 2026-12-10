"""Preprod log observer command and parser tests; no credentials are used."""
from __future__ import annotations
import json
import os
from pathlib import Path
from typing import Any
import unittest

from bcs_e2e.preprod_log_observer import (
    _extract_json_rows,
    build_provider_command,
    evaluate_preprod_log_rows,
    parse_json_with_progress,
    parse_provider_output,
    PreProdLogError,
    PreProdLogRequest,
    request_id_from_environment,
)


RAW_WITH_PROGRESS = """环境 pre
正在查询日志
[
  {"content":"trace-id stay-here marker"},
  {"content":"other"}
]
"""


class PreProdLogObserverTests(unittest.TestCase):
    def request(self) -> PreProdLogRequest:
        return PreProdLogRequest(
            environment='pre',
            app_name='agentclawscs',
            source='yuntu',
            trace_id='6393e4b9b9b3a3a1ef1ee126e5f0ba1b',
            start_time='2026-12-10 10:00:00',
            end_time='2026-12-10 10:10:00',
            must_contain=('marker',),
            must_not_contain=('forbidden',),
        )

    def test_parse_progress_then_json(self):
        parsed = parse_json_with_progress(RAW_WITH_PROGRESS)
        self.assertIsInstance(parsed, list)
        self.assertEqual(len(parsed), 2)
        rows = _extract_json_rows(parsed)
        self.assertEqual(rows[0]['content'], 'trace-id stay-here marker')

    def test_parse_provider_output_accepts_empty_json_array(self):
        self.assertEqual(parse_provider_output('progress\n[]'), [])

    def test_evaluate_rows(self):
        rows = [
            {'content': '6393e4b9b9b3a3a1ef1ee126e5f0ba1b marker'},
            {'content': 'other'},
            {'content': '6393e4b9b9b3a3a1ef1ee126e5f0ba1b forbidden'},
        ]
        request = self.request()
        result = evaluate_preprod_log_rows(request, rows)
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(result['matched_count'], 2)
        self.assertEqual(result['row_count'], 3)
        self.assertTrue(result['must_contain_results']['marker'])
        self.assertFalse(result['must_not_contain_results']['forbidden'])
        # Keep assertions explicit.
        self.assertEqual(result['must_contain_results'], {'marker': True})
        self.assertEqual(result['must_not_contain_results'], {'forbidden': False})

    def test_build_yuntu_command_uses_exact_time_range(self):
        request = self.request()
        command = build_provider_command(request)
        self.assertEqual(command[0], 'yuntu-cli')
        self.assertIn('--query', command)
        self.assertIn('6393e4b9b9b3a3a1ef1ee126e5f0ba1b', command)
        self.assertIn('--from', command)
        self.assertIn('--to', command)

    def test_validate_rejects_bad_source(self):
        req = self.request()
        with self.assertRaises(PreProdLogError):
            PreProdLogRequest(
                environment='pre',
                app_name='agentclawscs',
                source='not-a-source',
                trace_id='6393e4b9b9b3a3a1ef1ee126e5f0ba1b',
            ).validate()

    def test_build_observ_command_requires_target(self):
        with self.assertRaises(PreProdLogError):
            request = self.request()
            command = build_provider_command(PreProdLogRequest(
                environment='pre', app_name='agentclawscs', source='observ',
                trace_id=self.request().trace_id,
                start_time='2026-12-10 10:00:00',
                end_time='2026-12-10 10:10:00'))
            command

    def test_build_antlogs_command_uses_region_and_logstore(self):
        request = PreProdLogRequest(
            environment='pre', app_name='agentclawscs', source='antlogs',
            trace_id=self.request().trace_id,
            start_time='2026-12-10 10:00:00',
            end_time='2026-12-10 10:10:00',
            region='et15', logstore='bcs-common',
        )
        command = build_provider_command(request)
        self.assertEqual(command[0], 'antlogs-cli')
        self.assertIn('--region', command)
        self.assertIn('et15', command)
        self.assertIn('--logstore', command)
        self.assertIn('bcs-common', command)

    def test_request_id_comes_from_case_environment(self):
        old = os.environ.get("BCS_E2E_PREPUB_REQUEST_ID")
        try:
            os.environ["BCS_E2E_PREPUB_REQUEST_ID"] = "bcs-prepub-case-id"
            self.assertEqual(request_id_from_environment("fallback"), "bcs-prepub-case-id")
        finally:
            if old is None:
                os.environ.pop("BCS_E2E_PREPUB_REQUEST_ID", None)
            else:
                os.environ["BCS_E2E_PREPUB_REQUEST_ID"] = old

if __name__ == '__main__':
    unittest.main()
