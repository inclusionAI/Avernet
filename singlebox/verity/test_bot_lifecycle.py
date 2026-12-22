"""Exercise Singlebox's Bash lifecycle functions without a BCS or Bot process."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
TEMP = 'bot_12345678'
RESIDENT = 'bot_23456789'
# FakeBCS never authenticates. This public marker detects accidental copies
# of fixture token fields without generating or storing a credential.
SESSION_MARKER = 'dummy-singlebox-session-leak-marker'

# Stub the process boundary, not manifest parsing, path resolution or HTTP.
SHELL = r'''
source ./singlebox/singlebox.sh
apply_singlebox_mode_defaults
port_is_listening() { [ "$TEST_RUNNING" = true ]; }
bots_dynamic_runtime_matches() { port_is_listening "$3"; }
stop_port_processes_if_owned() { echo "$1" >> stopped; }
bots_dynamic_rule_process_matches() { return 1; }
command -v jq >/dev/null && declare -F "$1" >/dev/null || exit 127
bcs_stop() { :; }
set -x
"$@"
'''


def deletion(uuid):
    return [('DELETE', f'/bots/{uuid}'), ('GET', f'/bots/{uuid}')]


class BotLifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        # Sourcing the real entry point loads .env.local and makes .dependencies
        # next to it. Stage only source files, never the checkout's local state.
        for pattern in ('singlebox/singlebox.sh', 'singlebox/env/*.sh', 'singlebox/modules/*.sh',
                        'singlebox/modules/bots_purge.py', 'singlebox/lib/*.sh', 'apps/bcs/scripts/local_principal_env.sh'):
            for source in REPO.glob(pattern):
                target = self.root / source.relative_to(REPO)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)

        self.manifest = self.root / 'manifest'
        self.manifest.mkdir()
        self.runtime = self.root / 'runtime'
        self.bots = []
        self.sessions = {}
        self.files = []
        self.calls = []
        self.early_removal = []
        case = self

        class FakeBCS(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self):
                path = self.path.replace(SESSION_MARKER, '<redacted>')
                case.calls.append((self.command, path))
                # Observe local state *before* replying, including to the GET.
                for session, data in case.sessions.items():
                    if path == '/bots/' + data['bot_uuid'] and not session.is_file():
                        case.early_removal.append(path)
                status = next(case.statuses, 500)
                self.send_response(status)
                self.send_header('Content-Length', '0')
                self.end_headers()

            do_DELETE = do_GET = do_POST = do_PUT = do_PATCH = respond

        server = HTTPServer(('127.0.0.1', 0), FakeBCS)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.port = str(server.server_port)
        self.url = 'http://127.0.0.1:' + self.port

    def add_bot(self, profile, uuid, lifecycle=None):
        bot = dict(profile=profile, name='name-' + profile, source=profile,
                   summary='fixture', domains='utility', skills='reply')
        if lifecycle is not None:
            bot['lifecycle'] = lifecycle
        self.bots.append(bot)
        source = self.manifest / profile
        source.mkdir()
        for name in ('AGENTS.md', 'IDENTITY.md', 'KNOWLEDGE.md'):
            (source / name).touch()
        directory = self.runtime / 'profiles' / profile
        session = directory / '.bcs' / 'session.json'
        session.parent.mkdir(parents=True)
        data = dict(bot_uuid=uuid, token=SESSION_MARKER + '-' + profile, api_base_url=self.url)
        session.touch(mode=0o600, exist_ok=False)
        session.write_text(json.dumps(data))
        self.sessions[session] = data
        for parent in (directory, session.parent, self.runtime / 'workspaces' / profile):
            parent.mkdir(parents=True, exist_ok=True)
            note = parent / 'notes.txt'
            note.write_text(profile)
            self.files.append((note, profile))

    def invoke(self, command, *args, ok=True, running=False, legacy=False,
               statuses=(), removed=()):
        manifest = dict(version=1, port_start=31001, port_step=1, bots=self.bots)
        (self.manifest / 'bots.json').write_text(json.dumps(manifest))
        self.calls.clear()
        self.statuses = iter(statuses)
        result = subprocess.run(
            ['bash', '-c', SHELL, '_', command, *args], cwd=self.root,
            env={
                'PATH': os.environ['PATH'], 'HOME': str(self.root), 'TMPDIR': str(self.root),
                'STANDALONE_OPENCLAW_ROOT': str(self.runtime),
                'STANDALONE_RUNTIME_DIR': str(self.root / 'standalone'),
                'BOTS_PROFILE_DIR': '' if legacy else str(self.manifest),
                'BCS_PORT': self.port, 'BCS_API_BASE_URL': self.url,
                'TEST_RUNNING': 'true' if running else 'false',
            },
            capture_output=True, text=True, timeout=20, check=False,
        )
        output = result.stdout + result.stderr
        if SESSION_MARKER in output:
            self.fail('Bot token leaked in diagnostics or xtrace')
        for path in self.root.rglob('*'):
            if path not in self.sessions and path.is_file() and SESSION_MARKER.encode() in path.read_bytes():
                self.fail('Bot token persisted outside the session')
        self.assertGreaterEqual(result.returncode, 0, output)
        self.assertNotIn(result.returncode, (126, 127), output)
        self.assertEqual(result.returncode == 0, ok, output)
        self.assertEqual(self.early_removal, [])
        for session, expected in self.sessions.items():
            if session.parent.parent.name in removed:
                self.assertFalse(session.exists(), session)
            else:
                actual = json.loads(session.read_text())
                # Never include either token in an assertion diff.
                self.assertTrue(all(actual.get(k) == v for k, v in expected.items()), session)
        for note, value in self.files:
            self.assertTrue(note.read_text() == value, note)

    def test_dynamic_stop_and_clean_preserve_both_identities_and_workspaces(self):
        self.add_bot('keep', RESIDENT, 'resident')
        self.add_bot('temp', TEMP, 'ephemeral')
        self.invoke('bots_stop', running=True)
        self.assertCountEqual((self.root / 'stopped').read_text().splitlines(), ['31001', '31002'])
        self.assertEqual(self.calls, [])
        self.invoke('bots_clean')
        self.assertEqual(self.calls, [])

    def test_cli_requires_unambiguous_selection_and_reports_failure(self):
        self.add_bot('keep', RESIDENT)
        self.add_bot('temp', TEMP, 'ephemeral')
        for args in [('purge', 'all'), ('purge', 'bots', '--allow-resident'),
                     ('clean', 'bots', '--allow-resident'), ('purge', 'bots', '--bot-profile', 'keep'),
                     ('purge', 'bots', '--bot-profile', 'temp', '--bot-profile', 'keep'),
                     ('purge', 'bots', '--bot-profile', 'unknown')]:
            with self.subTest(args=args):
                self.invoke('main', *args, ok=False)
                self.assertEqual(self.calls, [])
        self.invoke('main', 'purge', 'bots', '--profile-dir', str(self.manifest), statuses=(403,), ok=False)
        self.assertEqual(self.calls, deletion(TEMP)[:1])
        self.invoke('main', 'purge', 'bots', '--bot-profile', 'temp', statuses=(200, 404), removed=('temp',))
        self.assertEqual(self.calls, deletion(TEMP))

    def test_group_clean_preserves_bcs_database(self):
        self.add_bot('keep', RESIDENT)
        data = self.root / 'standalone' / 'bcs_data'
        data.mkdir(parents=True)
        for name in ('bcs.db', 'bcs.db-wal', 'bcs.db-shm'):
            (data / name).write_text(name)
            self.files.append((data / name, name))
        self.invoke('bcs_bots_clean')
        self.assertEqual(self.calls, [])

    def test_default_purge_skips_explicit_and_implicit_residents(self):
        self.add_bot('keep', RESIDENT, 'resident')
        self.add_bot('temp', TEMP, 'ephemeral')
        self.add_bot('old', 'bot_34567890')
        self.invoke('bots_purge', '', 'false', statuses=(200, 404), removed=('temp',))
        self.assertEqual(self.calls, deletion(TEMP))

    def test_named_resident_requires_explicit_permission(self):
        self.add_bot('keep', RESIDENT, 'resident')
        self.add_bot('temp', TEMP, 'ephemeral')
        self.invoke('bots_purge', 'keep', 'false', ok=False)
        self.assertEqual(self.calls, [])
        self.invoke('bots_purge', 'keep', 'true', statuses=(200, 404), removed=('keep',))
        self.assertEqual(self.calls, deletion(RESIDENT))

    def test_purge_refuses_running_bot_without_stopping_it(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.invoke('bots_purge', 'temp', 'false', running=True, ok=False)
        self.assertFalse((self.root / 'stopped').exists())
        self.assertEqual(self.calls, [])

    def test_invalid_lifecycle_blocks_the_entire_purge(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.add_bot('bad', RESIDENT, 'temporary')
        self.invoke('bots_purge', '', 'false', ok=False)
        self.assertEqual(self.calls, [])

    def test_duplicate_uuid_blocks_bulk_and_named_purge(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.add_bot('keep', TEMP, 'resident')
        for target in ('', 'temp'):
            with self.subTest(target=target):
                self.invoke('bots_purge', target, 'false', ok=False)
                self.assertEqual(self.calls, [])

    def test_malformed_uuid_is_rejected_before_deletion(self):
        self.add_bot('temp', 'bot_invalid', 'ephemeral')
        self.invoke('bots_purge', '', 'false', ok=False)
        self.assertEqual(self.calls, [])

    def test_wrong_endpoint_and_symlink_are_not_authority_to_delete(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        path, data = next(iter(self.sessions.items()))
        data['api_base_url'] = 'https://example.invalid'
        path.write_text(json.dumps(data))
        self.invoke('bots_purge', '', 'false', ok=False)
        self.assertEqual(self.calls, [])
        data['api_base_url'] = self.url
        original = path.with_name('original')
        path.write_text(json.dumps(data))
        path.rename(original)
        self.sessions[original] = data
        path.symlink_to(original)
        self.invoke('bots_purge', '', 'false', ok=False)
        self.assertEqual(self.calls, [])

    def test_delete_forbidden_retains_session(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.invoke('bots_purge', '', 'false', ok=False, statuses=(403,))
        self.assertEqual(self.calls, deletion(TEMP)[:1])

    def test_initial_delete_not_found_is_not_a_confirmed_retry(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                self.invoke('bots_purge', '', 'false', ok=False, statuses=(404, 404))
                self.assertIn(self.calls, (deletion(TEMP)[:1], deletion(TEMP)))

    def test_unconfirmed_delete_retries_in_a_fresh_shell(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.invoke('bots_purge', '', 'false', ok=False, statuses=(200, 403))
        self.assertEqual(self.calls, deletion(TEMP))
        self.invoke('bots_clean')
        self.assertEqual(self.calls, [])
        self.invoke('bots_dynamic_preflight_existing_sessions', ok=False)
        self.assertEqual(self.calls, [])
        self.invoke('bots_purge', '', 'false', statuses=(404, 404), removed=('temp',))
        self.assertEqual(self.calls, deletion(TEMP))

    def test_retry_still_requires_get_not_found(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.invoke('bots_purge', '', 'false', ok=False, statuses=(200, 403))
        self.assertEqual(self.calls, deletion(TEMP))
        self.invoke('bots_purge', '', 'false', ok=False, statuses=(404, 200))
        self.assertEqual(self.calls, deletion(TEMP))

    def test_legacy_defaults_to_noop_and_requires_named_opt_in(self):
        profiles = ('ceo', 'product-manager', 'engineering', 'verification', 'customer-service')
        for index, profile in enumerate(profiles):
            self.add_bot(profile, f'bot_{12345678 + index}')
        self.invoke('bots_purge', '', 'false', legacy=True)
        self.assertEqual(self.calls, [])
        self.invoke('bots_purge', 'ceo', 'false', legacy=True, ok=False)
        self.assertEqual(self.calls, [])
        self.invoke('main', 'purge', 'bots', '--bot-profile', 'ceo', '--allow-resident', legacy=True, statuses=(200, 404), removed=('ceo',))
        self.assertEqual(self.calls, deletion(TEMP))


if __name__ == '__main__':
    unittest.main()
