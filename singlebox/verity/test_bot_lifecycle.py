"""Exercise Singlebox's Bash lifecycle functions without a BCS or Bot process."""

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote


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
port_is_listening() {
    if [ "${TEST_REAL_PORTS:-0}" = 1 ]; then
        [ "$1" = "$BCS_PORT" ] && return 1
        lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
        return $?
    fi
    if [ -n "${TEST_LISTENING_PORTS+x}" ]; then
        case ",${TEST_LISTENING_PORTS}," in
            *",$1,"*) return 0 ;;
        esac
        return 1
    fi
    [ "$TEST_RUNNING" = true ]
}
bots_dynamic_runtime_matches() { port_is_listening "$3"; }
stop_port_processes_if_owned() { echo "$1" >> stopped; }
bcs_stop() { echo "$BCS_PORT" >> bcs-stopped; }
write_progress() { bots_bootstrap_state > "$(bots_bootstrap_file)"; }
write_pid() { echo "$1" > "$(bots_dynamic_rule_pid_file)"; }
command -v jq >/dev/null && declare -F "$1" >/dev/null || exit 127
if [ "${FORCE_RM_FAILURE:-}" = true ]; then rm() { return 1; }; fi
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
                        'singlebox/modules/*.py', 'singlebox/lib/*.sh', 'apps/bcs/scripts/local_principal_env.sh'):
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
        self.barrier = None
        case = self

        class FakeBCS(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self):
                path = self.path.replace(SESSION_MARKER, '<redacted>')
                case.calls.append((self.command, path))
                # Observe local state *before* replying, including to the GET.
                for session, data in list(case.sessions.items()):
                    if unquote(path) == '/bots/' + data['bot_uuid'] and not session.is_file():
                        case.early_removal.append(path)
                if case.barrier is not None and self.command == 'DELETE':
                    try:
                        case.barrier.wait(timeout=10)
                    except threading.BrokenBarrierError:
                        pass
                if callable(case.statuses):
                    status = case.statuses(self.command, path)
                else:
                    status = next(case.statuses, 500)
                self.send_response(status)
                self.send_header('Content-Length', '0')
                self.end_headers()

            do_DELETE = do_GET = do_POST = do_PUT = do_PATCH = respond

        server = ThreadingHTTPServer(('127.0.0.1', 0), FakeBCS)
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

    def write_manifest(self):
        version = 2 if any('runtime' in bot for bot in self.bots) else 1
        manifest = dict(version=version, name='fixture', port_start=31001, port_step=1, bots=self.bots)
        (self.manifest / 'bots.json').write_text(json.dumps(manifest))

    def command_env(self, legacy=False, running=False, env=None):
        return {
            'PATH': os.environ['PATH'], 'HOME': str(self.root), 'TMPDIR': str(self.root),
            'STANDALONE_OPENCLAW_ROOT': str(self.runtime),
            'STANDALONE_RUNTIME_DIR': str(self.root / 'standalone'),
            'BOTS_PROFILE_DIR': '' if legacy else str(self.manifest),
            'BCS_PORT': self.port, 'BCS_API_BASE_URL': self.url,
            'TEST_RUNNING': 'true' if running else 'false', **(env or {}),
        }

    def invoke(self, command, *args, ok=True, running=False, legacy=False,
               statuses=(), removed=(), env=None):
        self.write_manifest()
        self.calls.clear()
        self.statuses = iter(statuses)
        self.barrier = None
        result = subprocess.run(
            ['bash', '-c', SHELL, '_', command, *args], cwd=self.root,
            env=self.command_env(legacy=legacy, running=running, env=env),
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
        if not ok:
            self.assertNotIn('bcsfuse cleaned', output)
        for session, expected in self.sessions.items():
            if session.parent.parent.name in removed:
                self.assertFalse(session.exists(), session)
            else:
                actual = json.loads(session.read_text())
                # Never include either token in an assertion diff.
                self.assertTrue(all(actual.get(k) == v for k, v in expected.items()), session)
        for note, value in self.files:
            self.assertTrue(note.read_text() == value, note)
        return output

    def test_rule_host_guards_equivalent_manifest_paths_including_old_pid_keys(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.make_rule()
        alias = self.root / 'alias'
        alias.symlink_to(self.manifest)
        pid_dir = self.root / 'singlebox/.dependencies'
        pid_dir.mkdir(exist_ok=True)
        binary = self.root / 'rule-host'
        with subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', str(binary),
                               'run', '--manifest', f'{self.manifest}//bots.json', '--bcs-url', self.url]) as proc:
            try:
                (pid_dir / 'bots_manifest_old_rule.pid').write_text(str(proc.pid))
                for directory in (str(self.manifest), str(self.manifest) + '/', './manifest', str(alias)):
                    with self.subTest(directory=directory):
                        self.invoke('main', 'purge', 'bots', '--profile-dir', directory, ok=False,
                                    env={'BCS_RULE_BOT_BIN': str(binary)})
                        self.assertIsNone(proc.poll())
                        self.assertEqual(self.calls, [])
            finally:
                proc.terminate()
        self.invoke('main', 'purge', 'bots', '--profile-dir', './manifest', statuses=(200, 404), removed=('temp',))
        self.assertEqual(self.calls, deletion(TEMP))

    def make_rule(self):
        self.bots[-1].pop('source')
        self.bots[-1]['runtime'] = dict(type='rule', behavior=dict(type='echo', repeat=1))

    def test_chinese_nickname_and_header_validation_before_pending_record(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        marker = next(iter(self.sessions)).with_name('purge-pending.json')
        self.invoke('bots_purge', ok=False, env={'BCS_MOCK_USER_ID': 'bad\nheader'})
        self.assertFalse(marker.exists())
        self.assertEqual(self.calls, [])
        self.invoke('bots_purge', statuses=(200, 404), removed=('temp',),
                    env={'BCS_MOCK_USER_NICK_NAME': '测试用户'})
        self.assertFalse(marker.exists())
        self.assertEqual(self.calls, deletion(TEMP))

    def test_dash_profile_requires_equals_and_resident_opt_in(self):
        self.add_bot('-echo', RESIDENT)
        self.make_rule()
        for args in [('--bot-profile', '-echo', '--allow-resident'), ('--bot-profile=-echo',),
                     ('--bot-profile=',), ('--bot-profile=-echo', '--bot-profile=-echo', '--allow-resident')]:
            self.invoke('main', 'purge', 'bots', *args, ok=False)
            self.assertEqual(self.calls, [])
        self.invoke('main', 'purge', 'bots', '--bot-profile=-echo', '--allow-resident',
                    statuses=(200, 404), removed=('-echo',))
        self.assertEqual(self.calls, deletion(RESIDENT))

    def explicit_openclaw(self, name):
        self.add_bot('helper', name, 'resident')
        self.bots[-1]['name'] = name
        config = self.runtime / 'profiles/helper/openclaw.json'
        config.write_text(json.dumps({
            'channels': {'bcs': {'enabled': True, 'botId': name, 'bcsUrl': f'ws://127.0.0.1:{self.port}/ws/bot'}},
            'agents': {'defaults': {'workspace': str(self.runtime / 'workspaces/helper')}},
            'gateway': {'port': 31001, 'mode': 'local'},
        }))

    def test_explicit_id_must_match_config_and_session_and_be_one_encoded_segment(self):
        name = '协作助手 ?#%'
        self.explicit_openclaw(name)
        session, data = next(iter(self.sessions.items()))
        data['bot_uuid'] = TEMP
        session.write_text(json.dumps(data))
        self.invoke('bots_purge', 'helper', 'true', ok=False)
        self.assertEqual(self.calls, [])
        data['bot_uuid'] = name
        session.write_text(json.dumps(data))
        self.invoke('bots_purge', 'helper', 'true', statuses=(200, 404), removed=('helper',))
        self.assertEqual(self.calls, deletion(quote(name, safe='')))

    def test_explicit_id_rejects_path_traversal(self):
        self.explicit_openclaw('../bots')
        self.invoke('bots_purge', 'helper', 'true', ok=False)
        self.assertEqual(self.calls, [])

    def test_unselected_openclaw_identity_in_mixed_group(self):
        self.explicit_openclaw('协作助手')
        self.add_bot('temp', TEMP, 'ephemeral')
        self.make_rule()
        self.invoke('bots_purge', statuses=(200, 404), removed=('temp',))
        self.assertEqual(self.calls, deletion(TEMP))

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

    def test_clean_bcsfuse_propagates_deletion_failure(self):
        data = self.root / 'standalone/bcsfuse/data'
        data.mkdir(parents=True)
        db = data / 'old.db'
        db.write_text('original')
        hidden = data / '.keep'
        hidden.write_text('preserved')
        data.chmod(0o555)
        try:
            # Root can still unlink from a 0555 directory; inject the same
            # rm failure there. Unprivileged runs exercise actual permissions.
            self.invoke('main', 'clean', 'bcsfuse', ok=False,
                        env={'FORCE_RM_FAILURE': 'true' if os.access(data, os.W_OK) else 'false'})
            self.assertEqual(db.read_text(), 'original')
        finally:
            data.chmod(0o755)
        self.invoke('main', 'clean', 'bcsfuse')
        self.assertFalse(db.exists())
        self.assertEqual(hidden.read_text(), "preserved")

    def local_database(self):
        paths = []
        for directory, names in (
            ('bcs_data', ('bcs.db', 'bcs.db-wal', 'bcs.db-shm', 'bcs.db-journal')),
            ('bcs-config', ('bcs-config.toml', 'bcs-config-local.toml', 'catalog-labels.toml',
                            'agent-card-template-local.toml')),
        ):
            parent = self.root / 'standalone' / directory
            parent.mkdir(parents=True)
            note = parent / 'custom.txt'
            note.write_text('user')
            self.files.append((note, 'user'))
            for name in names:
                paths.append(parent / name)
                paths[-1].write_text(name)
        return paths

    def test_composite_clean_preserves_database_messages(self):
        data = self.root / 'standalone/bcs_data'
        config = self.root / 'standalone/bcs-config'
        data.mkdir(parents=True)
        config.mkdir(parents=True)
        db = data / 'bcs.db'
        connection = sqlite3.connect(db)
        connection.execute('create table messages (body text not null)')
        connection.execute('insert into messages values (?)', ('kept history',))
        connection.commit()
        connection.close()
        generated = [config / name for name in ('bcs-config.toml', 'bcs-config-local.toml',
                                                'catalog-labels.toml')]
        for target in ('bcs_frontend', 'bbs_demo'):
            with self.subTest(target=target):
                for path in generated:
                    path.write_text('generated')
                self.invoke('main', 'clean', target, legacy=True)
                self.assertTrue(all(not path.exists() for path in generated))
                self.assertTrue(db.exists())
                connection = sqlite3.connect(db)
                try:
                    rows = connection.execute('select body from messages').fetchall()
                finally:
                    connection.close()
                self.assertEqual(rows, [('kept history',)])

    def test_clean_bcs_refuses_baas_managed_session_before_stopping_bcs(self):
        paths = self.local_database()
        session = self.root / 'test-bots/staff_mock-user/default/openclaw/.bcs/session.json'
        session.parent.mkdir(parents=True)
        data = dict(bot_uuid=TEMP, token=SESSION_MARKER + '-baas', api_base_url=self.url)
        session.write_text(json.dumps(data))
        self.sessions[session] = data
        self.invoke('main', 'clean', 'bcs', legacy=True, ok=False)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertTrue(session.exists())
        self.assertFalse((self.root / 'bcs-stopped').exists())
        self.assertEqual(self.calls, [])

    def test_clean_bcs_refuses_stale_baas_session_backup_before_stopping_bcs(self):
        paths = self.local_database()
        session = (self.root / 'singlebox/.dependencies/data/.baas-bcs-sessions/'
                   'staff_mock-user/default/openclaw/.bcs/session.json')
        session.parent.mkdir(parents=True)
        data = dict(bot_uuid=TEMP, token=SESSION_MARKER + '-baas-backup', api_base_url=self.url)
        session.write_text(json.dumps(data))
        self.sessions[session] = data
        self.invoke('main', 'clean', 'bcs', legacy=True, ok=False)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertTrue(session.exists())
        self.assertFalse((self.root / 'bcs-stopped').exists())
        self.assertEqual(self.calls, [])

    def test_clean_bcs_refuses_unreadable_baas_session_directories(self):
        paths = self.local_database()
        for index, relative in enumerate((
                'test-bots/staff_mock-user/default/openclaw/.bcs/session.json',
                'singlebox/.dependencies/data/.baas-bcs-sessions/staff_mock-user/default/openclaw/.bcs/session.json')):
            with self.subTest(relative=relative):
                session = self.root / relative
                session.parent.mkdir(parents=True, exist_ok=True)
                data = dict(bot_uuid=f'bot_{12345678 + index}',
                            token=SESSION_MARKER + f'-unreadable-{index}', api_base_url=self.url)
                session.write_text(json.dumps(data))
                self.sessions[session] = data
                session.parent.chmod(0o111)
                try:
                    self.invoke('main', 'clean', 'bcs', legacy=True, ok=False)
                finally:
                    session.parent.chmod(0o755)
                self.assertTrue(all(path.exists() for path in paths))
                self.assertTrue(session.exists())
                self.assertFalse((self.root / 'bcs-stopped').exists())
                self.assertEqual(self.calls, [])
                session.unlink()
                self.sessions.pop(session)

    def test_group_reset_rejects_gateway_port_mismatch_before_stopping(self):
        paths = self.local_database()
        self.explicit_openclaw(TEMP)
        config = self.runtime / 'profiles/helper/openclaw.json'
        saved = json.loads(config.read_text())
        saved['gateway']['port'] = 31005
        config.write_text(json.dumps(saved))
        output = self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', str(self.manifest),
                             running=True, ok=False)
        self.assertIn('31005', output)
        self.assertIn('port', output)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertTrue(all(path.exists() for path in self.sessions))
        self.assertFalse((self.root / 'bcs-stopped').exists())
        self.assertEqual(self.calls, [])
        saved['gateway']['port'] = 31001
        config.write_text(json.dumps(saved))
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', str(self.manifest),
                    removed=('helper',))
        self.assertFalse(any(path.exists() for path in paths))

    def test_purge_syncs_matching_first_start_progress(self):
        paths = self.local_database()
        self.add_bot('temp', TEMP, 'ephemeral')
        self.add_bot('keep', RESIDENT, 'resident')
        keep_session = next(path for path in self.sessions if path.parent.parent.name == 'keep')
        self.sessions.pop(keep_session)
        keep_session.unlink()
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        state = json.loads(progress.read_text())
        self.assertEqual(state['bots']['temp']['uuid'], TEMP)
        self.assertIsNone(state['bots']['keep']['uuid'])
        temp_session = next(path for path in self.sessions if path.parent.parent.name == 'temp')
        self.invoke('bots_purge', '', 'false', statuses=(200, 404), removed=('temp',))
        self.assertFalse(progress.exists())
        self.assertFalse(temp_session.exists())
        self.sessions.pop(temp_session)
        self.invoke('bots_dynamic_preflight_existing_sessions', ok=True)
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', './manifest/')
        self.assertFalse(any(path.exists() for path in paths))

    def test_purge_keeps_updated_progress_while_another_identity_remains(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.add_bot('keep', RESIDENT, 'resident')
        self.add_bot('pending', 'bot_34567890', 'resident')
        pending_session = next(path for path in self.sessions if path.parent.parent.name == 'pending')
        self.sessions.pop(pending_session)
        pending_session.unlink()
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        self.invoke('bots_purge', '', 'false', statuses=(200, 404), removed=('temp',))
        self.assertTrue(progress.exists())
        state = json.loads(progress.read_text())
        self.assertIsNone(state['bots']['temp']['uuid'])
        self.assertEqual(state['bots']['keep']['uuid'], RESIDENT)
        self.assertIsNone(state['bots']['pending']['uuid'])

    def test_purge_refuses_progress_with_different_uuid_before_deletion(self):
        self.add_bot('temp', TEMP, 'ephemeral')
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        state = json.loads(progress.read_text())
        state['bots']['temp']['uuid'] = 'bot_deadbeef'
        progress.write_text(json.dumps(state))
        self.invoke('bots_purge', '', 'false', ok=False)
        self.assertEqual(self.calls, [])
        self.assertTrue(all(path.exists() for path in self.sessions))

    def test_purge_persists_progress_before_removing_session_and_retry_marker(self):
        paths = self.local_database()
        self.add_bot('temp', TEMP, 'ephemeral')
        self.add_bot('keep', RESIDENT, 'resident')
        keep_session = next(path for path in self.sessions if path.parent.parent.name == 'keep')
        self.sessions.pop(keep_session)
        keep_session.unlink()
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        temp_session = next(path for path in self.sessions if path.parent.parent.name == 'temp')
        marker = temp_session.with_name('purge-pending.json')
        profiles = self.runtime / 'profiles'
        profiles.chmod(0o555)
        try:
            self.invoke('bots_purge', '', 'false', ok=False, statuses=(200, 404))
        finally:
            profiles.chmod(0o755)
        self.assertEqual(self.calls, deletion(TEMP))
        self.assertTrue(temp_session.exists())
        self.assertTrue(marker.exists())
        self.assertEqual(json.loads(progress.read_text())['bots']['temp']['uuid'], TEMP)
        self.invoke('bots_purge', '', 'false', statuses=(404, 404), removed=('temp',))
        self.assertFalse(progress.exists())
        self.assertFalse(temp_session.exists())
        self.assertFalse(marker.exists())
        self.sessions.pop(temp_session)
        self.invoke('bots_dynamic_preflight_existing_sessions', ok=True)
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', './manifest/')
        self.assertFalse(any(path.exists() for path in paths))

    def test_concurrent_purges_serialize_progress_updates(self):
        paths = self.local_database()
        self.add_bot('a', TEMP, 'ephemeral')
        self.add_bot('b', 'bot_34567890', 'ephemeral')
        self.add_bot('keep', RESIDENT, 'resident')
        keep_session = next(path for path in self.sessions if path.parent.parent.name == 'keep')
        self.sessions.pop(keep_session)
        keep_session.unlink()
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        self.write_manifest()
        self.calls.clear()
        self.early_removal.clear()
        self.statuses = lambda method, path: 200 if method == 'DELETE' else 404
        self.barrier = threading.Barrier(2)
        env = self.command_env()
        procs = [subprocess.Popen(
            ['bash', '-c', SHELL, '_', 'bots_purge', profile, 'false'],
            cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for profile in ('a', 'b')]
        outputs = []
        for proc in procs:
            out, err = proc.communicate(timeout=20)
            outputs.append((proc.returncode, out + err))
        self.barrier = None
        for code, output in outputs:
            self.assertGreaterEqual(code, 0, output)
            self.assertNotIn(code, (126, 127), output)
            self.assertEqual(code, 0, output)
            self.assertNotIn(SESSION_MARKER, output)
        self.assertEqual(self.early_removal, [])
        self.assertCountEqual(self.calls, deletion(TEMP) + deletion('bot_34567890'))
        for profile in ('a', 'b'):
            session = next(path for path in self.sessions if path.parent.parent.name == profile)
            self.assertFalse(session.exists())
            self.assertFalse(session.with_name('purge-pending.json').exists())
            self.sessions.pop(session)
        self.assertFalse(progress.exists())
        self.invoke('bots_dynamic_preflight_existing_sessions', ok=True)
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', './manifest/')
        self.assertFalse(any(path.exists() for path in paths))

    def test_concurrent_purges_share_lock_across_symlinked_profile_root(self):
        paths = self.local_database()
        self.add_bot('a', TEMP, 'ephemeral')
        self.add_bot('b', 'bot_34567890', 'ephemeral')
        self.add_bot('keep', RESIDENT, 'resident')
        keep_session = next(path for path in self.sessions if path.parent.parent.name == 'keep')
        self.sessions.pop(keep_session)
        keep_session.unlink()
        alias = self.root / 'runtime-alias'
        alias.symlink_to(self.runtime)
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        self.write_manifest()
        self.calls.clear()
        self.early_removal.clear()
        self.statuses = lambda method, path: 200 if method == 'DELETE' else 404
        self.barrier = threading.Barrier(2)
        env_a = self.command_env()
        env_b = dict(env_a, STANDALONE_OPENCLAW_ROOT=str(alias))
        procs = [subprocess.Popen(
            ['bash', '-c', SHELL, '_', 'bots_purge', profile, 'false'],
            cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for profile, env in (('a', env_a), ('b', env_b))]
        outputs = []
        for proc in procs:
            out, err = proc.communicate(timeout=20)
            outputs.append((proc.returncode, out + err))
        self.barrier = None
        for code, output in outputs:
            self.assertGreaterEqual(code, 0, output)
            self.assertNotIn(code, (126, 127), output)
            self.assertEqual(code, 0, output)
            self.assertNotIn(SESSION_MARKER, output)
        self.assertEqual(self.early_removal, [])
        self.assertCountEqual(self.calls, deletion(TEMP) + deletion('bot_34567890'))
        for profile in ('a', 'b'):
            session = next(path for path in self.sessions if path.parent.parent.name == profile)
            self.assertFalse(session.exists())
            self.assertFalse(session.with_name('purge-pending.json').exists())
            self.sessions.pop(session)
        self.assertFalse(progress.exists())
        self.invoke('bots_dynamic_preflight_existing_sessions', ok=True)
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', './manifest/')
        self.assertFalse(any(path.exists() for path in paths))

    def test_clean_bcs_requires_an_explicit_local_target_and_closed_database(self):
        paths = self.local_database()
        self.invoke('main', 'clean', legacy=True, ok=False)
        self.invoke('main', '--bcs-env', 'dev', 'clean', 'bcs', legacy=True, ok=False)
        self.invoke('main', 'clean', 'bcs', legacy=True, running=True, ok=False)
        with paths[0].open():
            self.invoke('main', 'clean', 'bcs', legacy=True, ok=False)
        self.assertTrue(all(p.exists() for p in paths))
        self.invoke('main', 'clean', 'bcs', legacy=True)
        self.assertFalse(any(p.exists() for p in paths))
        self.invoke('main', 'clean', 'bcs', legacy=True)

    def test_database_reset_requires_matching_group_and_preserves_workspaces(self):
        paths = self.local_database()
        self.add_bot('keep', RESIDENT)
        for target in ('bcs', 'bcs_bots', 'all'):
            self.invoke('main', 'clean', target, legacy=True, ok=False)
        self.invoke('main', 'clean', 'bots')
        self.invoke('main', 'clean', 'bcs_bots', running=True, ok=False)
        self.invoke('main', 'clean', 'bcs_bots', env={'FORCE_RM_FAILURE': 'true'}, ok=False)
        self.assertTrue(all(p.exists() for p in paths))
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', './manifest/', removed=('keep',))
        self.assertFalse(any(p.exists() for p in paths))
        self.assertEqual(self.calls, [])

    def test_group_reset_refuses_pending_foreign_or_unsafe_state(self):
        paths = self.local_database()
        self.add_bot('keep', RESIDENT)
        session, original = next(iter(self.sessions.items()))
        for marker in (session.with_name('purge-pending.json'), self.runtime / 'profiles/.singlebox-bootstrap-other.json'):
            marker.write_text('{}')
            self.invoke('main', 'clean', 'bcs_bots', ok=False)
            self.assertEqual(marker.read_text(), '{}')
            marker.unlink()
        original['api_base_url'] = 'http://other.invalid'
        session.write_text(json.dumps(original))
        self.invoke('main', 'clean', 'bcs_bots', ok=False)
        original['api_base_url'] = self.url
        session.write_text(json.dumps(original))
        linked = paths[0].parent.with_name('original')
        paths[0].parent.rename(linked)
        paths[0].parent.symlink_to(linked)
        self.invoke('main', 'clean', 'bcs_bots', ok=False)
        self.assertTrue(all(p.exists() for p in paths))
        self.assertEqual(self.calls, [])

    def test_matching_first_start_checkpoint_is_reset_only_with_group(self):
        paths = self.local_database()
        self.add_bot('keep', RESIDENT)
        self.bots.append(dict(self.bots[0], name='second', profile='new'))
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        self.invoke('main', 'clean', 'bots')
        self.assertTrue(progress.exists())
        self.invoke('main', 'clean', 'bcs', legacy=True, ok=False)
        self.invoke('main', 'clean', 'bcs_bots', removed=('keep',))
        self.assertFalse(progress.exists())
        self.assertFalse(any(p.exists() for p in paths))

    def test_unverified_live_pids_block_reset_without_losing_evidence(self):
        paths = self.local_database()
        self.add_bot('temp', TEMP, 'ephemeral')
        self.make_rule()
        fuse_pid = self.root / 'standalone/bcsfuse/pids/open_core.pid'
        fuse_pid.parent.mkdir(parents=True)
        with subprocess.Popen(['sleep', '60'], cwd=self.root) as other:
            try:
                fuse_pid.write_text(str(other.pid))
                self.invoke('main', 'clean', 'bcsfuse', legacy=True, ok=False)
                self.assertTrue(fuse_pid.exists())
                self.invoke('write_pid', str(other.pid))
                pid, = (self.root / 'singlebox/.dependencies').glob('bots_*_rule.pid')
                self.invoke('main', 'clean', 'bcs_bots', ok=False)
                self.assertTrue(pid.exists())
                self.assertIsNone(other.poll())
                self.assertTrue(all(p.exists() for p in paths))
            finally:
                other.terminate()

    def test_clean_all_scopes_bcsfuse_and_database_to_standalone(self):
        self.explicit_openclaw('协作助手')
        paths = self.local_database()
        fuse = self.root / 'standalone/bcsfuse/data/index.db'
        shared = self.root / 'apps/bcsfuse/data/index.db'
        for path in (fuse, shared):
            path.parent.mkdir(parents=True)
            path.write_text('data')
        self.invoke('main', 'clean', 'all', removed=('helper',))
        self.assertFalse(any(p.exists() for p in paths + [fuse]))
        self.assertTrue((self.runtime / 'profiles/helper/openclaw.json').is_file())
        self.assertEqual(shared.read_text(), 'data')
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

    def test_purge_long_profile_dir_completes_with_bounded_sidecar_names(self):
        paths = self.local_database()
        self.add_bot('temp', TEMP, 'ephemeral')
        self.add_bot('keep', RESIDENT, 'resident')
        keep_session = next(path for path in self.sessions if path.parent.parent.name == 'keep')
        self.sessions.pop(keep_session)
        keep_session.unlink()
        long_manifest = self.root / ('a' * 215)
        self.manifest.rename(long_manifest)
        self.manifest = long_manifest
        self.invoke('write_progress')
        progress, = (self.runtime / 'profiles').glob('.singlebox-bootstrap-*.json')
        self.assertEqual(len(progress.name.encode()), 254)
        temp_session = next(path for path in self.sessions if path.parent.parent.name == 'temp')
        marker = temp_session.with_name('purge-pending.json')
        self.invoke('bots_purge', '', 'false', statuses=(200, 404), removed=('temp',))
        self.assertFalse(progress.exists())
        self.assertFalse(temp_session.exists())
        self.assertFalse(marker.exists())
        self.sessions.pop(temp_session)
        self.invoke('bots_dynamic_preflight_existing_sessions', ok=True)
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', str(self.manifest))
        self.assertFalse(any(path.exists() for path in paths))

    def test_legacy_reset_rejects_gateway_port_mismatch_before_stopping(self):
        paths = self.local_database()
        db = self.root / 'standalone/bcs_data/bcs.db'
        for suffix in ('', '-wal', '-shm', '-journal'):
            sidecar = Path(str(db) + suffix)
            if sidecar in paths:
                paths.remove(sidecar)
            if sidecar.exists():
                sidecar.unlink()
        connection = sqlite3.connect(db)
        connection.execute('create table messages (body text not null)')
        connection.execute('insert into messages values (?)', ('kept history',))
        connection.commit()
        connection.close()
        paths.append(db)
        listeners = []
        for _ in range(5):
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', 0))
            listener.listen(5)
            self.addCleanup(listener.close)
            listeners.append(listener)
        old_ports = [listener.getsockname()[1] for listener in listeners]
        new_sockets = []
        for _ in range(5):
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.bind(('127.0.0.1', 0))
            new_sockets.append(listener)
        new_ports = [listener.getsockname()[1] for listener in new_sockets]
        for listener in new_sockets:
            listener.close()
        profiles = ('ceo', 'product-manager', 'engineering', 'verification', 'customer-service')
        for index, (profile, old_port) in enumerate(zip(profiles, old_ports)):
            uuid = f'bot_{12345678 + index}'
            self.add_bot(profile, uuid)
            config = self.runtime / 'profiles' / profile / 'openclaw.json'
            config.write_text(json.dumps({
                'channels': {'bcs': {'enabled': True, 'botId': uuid,
                                     'bcsUrl': f'ws://127.0.0.1:{self.port}/ws/bot'}},
                'agents': {'defaults': {'workspace': str(self.runtime / 'workspaces' / profile)}},
                'gateway': {'port': old_port, 'mode': 'local'},
            }))
        ports_file = self.root / 'standalone/bcs_bot_ports.env'
        ports_file.write_text(''.join(
            f'BOT{index + 1}_PORT={port}\n' for index, port in enumerate(new_ports)))
        stack_script = self.root / 'apps/bcs/scripts/start_bcs_bots.sh'
        stack_script.parent.mkdir(parents=True, exist_ok=True)
        stack_script.write_text('#!/usr/bin/env bash\nexit 0\n')
        stack_script.chmod(0o755)
        output = self.invoke('main', 'clean', 'bcs_bots', legacy=True,
                             env={'TEST_REAL_PORTS': '1'}, ok=False)
        self.assertIn('port mismatch', output)
        self.assertIn(str(old_ports[0]), output)
        self.assertIn(str(new_ports[0]), output)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertTrue(all(path.exists() for path in self.sessions))
        self.assertFalse((self.root / 'bcs-stopped').exists())
        self.assertEqual(self.calls, [])
        connection = sqlite3.connect(db)
        try:
            self.assertEqual(connection.execute('select body from messages').fetchall(),
                             [('kept history',)])
        finally:
            connection.close()
        for port in old_ports:
            with socket.create_connection(('127.0.0.1', port), timeout=2):
                pass
        for profile, port in zip(profiles, new_ports):
            config = self.runtime / 'profiles' / profile / 'openclaw.json'
            data = json.loads(config.read_text())
            data['gateway']['port'] = port
            config.write_text(json.dumps(data))
        for listener in listeners:
            listener.close()
        self.invoke('main', 'clean', 'bcs_bots', legacy=True,
                    env={'TEST_REAL_PORTS': '1'}, removed=profiles)
        self.assertFalse(any(path.exists() for path in paths))

    def test_group_reset_rejects_rule_profile_with_stale_openclaw_config(self):
        paths = self.local_database()
        db = self.root / 'standalone/bcs_data/bcs.db'
        for suffix in ('', '-wal', '-shm', '-journal'):
            sidecar = Path(str(db) + suffix)
            if sidecar in paths:
                paths.remove(sidecar)
            if sidecar.exists():
                sidecar.unlink()
        connection = sqlite3.connect(db)
        connection.execute('create table messages (body text not null)')
        connection.execute('insert into messages values (?)', ('kept history',))
        connection.commit()
        connection.close()
        paths.append(db)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', 0))
        listener.listen(5)
        self.addCleanup(listener.close)
        old_port = listener.getsockname()[1]
        self.add_bot('keep', RESIDENT, 'resident')
        self.make_rule()
        config = self.runtime / 'profiles/keep/openclaw.json'
        config.write_text(json.dumps({
            'channels': {'bcs': {'enabled': True, 'botId': RESIDENT,
                                 'bcsUrl': f'ws://127.0.0.1:{self.port}/ws/bot'}},
            'agents': {'defaults': {'workspace': str(self.runtime / 'workspaces/keep')}},
            'gateway': {'port': old_port, 'mode': 'local'},
        }))
        output = self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', str(self.manifest),
                             env={'TEST_REAL_PORTS': '1'}, ok=False)
        self.assertIn('OpenClaw configuration', output)
        self.assertTrue(all(path.exists() for path in paths))
        self.assertTrue(all(path.exists() for path in self.sessions))
        self.assertFalse((self.root / 'bcs-stopped').exists())
        self.assertEqual(self.calls, [])
        connection = sqlite3.connect(db)
        try:
            self.assertEqual(connection.execute('select body from messages').fetchall(),
                             [('kept history',)])
        finally:
            connection.close()
        with socket.create_connection(('127.0.0.1', old_port), timeout=2):
            pass
        listener.close()
        config.unlink()
        self.invoke('main', 'clean', 'bcs_bots', '--profile-dir', str(self.manifest),
                    env={'TEST_REAL_PORTS': '1'}, removed=('keep',))
        self.assertFalse(any(path.exists() for path in paths))


if __name__ == '__main__':
    unittest.main()
