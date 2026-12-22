"""Offline CLI registration and ledger checks for the dual slow-Judge case."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import bcs_e2e.slow_judge.dual_case_run as dual
from bcs_e2e.inventory import load_executor_migration
from bcs_e2e.local_judge_contract import PARENT
from bcs_e2e.slow_judge import contract as family
from bcs_e2e.slow_judge.contract import OBLIGATION_COUNT


class SlowJudgeDualRegistrationTests(unittest.TestCase):
    """Registration, ledger and backlog-row fences for the dual slow-Judge slice."""

    def test_registration_equivalent_to_planned_slice(self):
        from bcs_e2e.case_command_registration import CASE_COMMANDS
        from bcs_e2e.migration_inventory import migration_plan
        registered = dual.COMMAND in CASE_COMMANDS
        plan = migration_plan()
        planned = any(row.get('execution_command') == dual.COMMAND
                      for row in plan['local_backlog_case_slices'])
        self.assertEqual(registered, planned)
        row = next(row for row in plan['local_backlog_case_slices']
                   if row['case_id'] == dual.DUAL_CASE_ID)
        self.assertEqual(row['suite'], dual.DUAL_SUITE)
        self.assertEqual(row['legacy_id'], PARENT)
        self.assertEqual(row['status'], 'LOCAL_EXECUTOR_ONLY_BACKLOG')
        self.assertEqual(row['canonical_reporting'], 'DUAL_CASE_RECEIPT')
        self.assertEqual(row['execution_command'], dual.COMMAND)
        self.assertEqual(row['report_command'], '')
        self.assertEqual(row['required_assertion_count'], OBLIGATION_COUNT)
        self.assertEqual(len(row['requirement_ids']), OBLIGATION_COUNT)
        self.assertEqual(row['required_parameters'], [
            'profile', 'binary', 'binary_sha256', 'cli_binary', 'cli_binary_sha256',
            'state_dir', 'run_id', 'confirm_run_id', 'allow_write'])
        self.assertEqual(row['environment'], family.ENVIRONMENT)
        self.assertFalse(row['release_parent_denominator'])
        self.assertTrue(row['independent_slice'])
        self.assertEqual(row['remote_validation'], 'NOT_RUN')
        self.assertFalse(row['grants_release_credit'])
        self.assertEqual(row['source_map'], 'slow-judge-dual-migration-contract.json')
        self.assertTrue(any(isinstance(item, dict)
                            and item.get('dual_case_id') == dual.DUAL_CASE_ID
                            for item in plan['additional_source_maps']))

    def test_cli_exposes_the_dual_command_and_ledger_pins_the_dual_admission(self):
        from bcs_e2e.case_command_registration import CASE_COMMANDS
        self.assertIn(dual.COMMAND, CASE_COMMANDS)
        row = load_executor_migration()[PARENT]
        self.assertEqual(row['mode'], 'DUAL')
        self.assertEqual(row['preprod_verdict'], 'NOT_RUN')
        self.assertEqual(row['gates'], ['MOCK'])
        self.assertEqual(row['notes'], [])

    def test_local_registries_expose_the_owned_aliases_without_dual_duplication(self):
        from bcs_e2e.local_story_commands import LOCAL_STORY_COMMANDS
        self.assertIn('local-slow-judge-run', LOCAL_STORY_COMMANDS)
        self.assertIn('local-slow-judge-report', LOCAL_STORY_COMMANDS)
        self.assertNotIn('dual-slow-judge-run', LOCAL_STORY_COMMANDS)

    def test_registration_seam_builds_the_frozen_ten_flag_parser(self):
        import argparse
        parser = argparse.ArgumentParser()
        commands = parser.add_subparsers(dest='command')
        dual.register_slow_judge_dual_case_commands(commands)
        registered = commands.choices[dual.COMMAND]
        expected = set(family.REQUIRED_PARAMETERS) | set(family.OPTIONAL_PARAMETERS)
        self.assertEqual(
            {a.dest for a in registered._actions if a.dest != 'help'}, expected)

    def test_runner_help_exposes_the_command_contract(self):
        import subprocess
        runner = Path(__file__).resolve().parents[1] / 'runner.py'
        completed = subprocess.run(
            [sys.executable, str(runner), dual.COMMAND, '--help'],
            capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(dual.COMMAND, completed.stdout)
        for flag in ('--profile', '--binary-sha256', '--cli-binary',
                     '--leaf-root', '--confirm-run-id', '--allow-write'):
            self.assertIn(flag, completed.stdout)


if __name__ == '__main__':
    unittest.main()
