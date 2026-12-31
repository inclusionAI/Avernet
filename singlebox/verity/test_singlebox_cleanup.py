"""Unit tests for Singlebox cleanup error propagation, path guards, and stop/restart preservation."""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]


class SingleboxCleanupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for pattern in (
            'singlebox/singlebox.sh',
            'singlebox/standalone.sh',
            'singlebox/env/*.sh',
            'singlebox/modules/*.sh',
            'singlebox/lib/*.sh',
            'apps/bcs/scripts/local_principal_env.sh',
            'apps/bcs/scripts/bcs_bots/openclaw_process.sh',
        ):
            for source in REPO.glob(pattern):
                target = self.root / source.relative_to(REPO)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                if source.name in ('singlebox.sh', 'standalone.sh'):
                    target.chmod(0o755)

        # Keep BCS_DIR/scripts/start_bcs_bots.sh resolvable in staged repo.
        stack_script = self.root / 'apps/bcs/scripts/start_bcs_bots.sh'
        stack_script.parent.mkdir(parents=True, exist_ok=True)
        stack_script.write_text('#!/usr/bin/env bash\nexit 0\n')
        stack_script.chmod(0o755)

        self.dep_dir = self.root / 'singlebox' / '.dependencies'
        self.standalone_runtime = self.dep_dir / 'standalone'
        self.log_dir = self.dep_dir / 'logs'
        self.bcs_data = self.dep_dir / 'bcs_data'
        self.bcs_config_dir = self.dep_dir / 'bcs_config'
        self.bcsfuse_dir = self.root / 'bcsfuse'
        self.bcsfuse_runtime = self.dep_dir / 'bcsfuse_runtime'
        self.openclaw_root = self.root / 'openclaw_root'
        self.profile_dir = self.root / 'manifest'
        for path in (
            self.standalone_runtime,
            self.log_dir,
            self.bcs_data,
            self.bcs_config_dir,
            self.bcsfuse_dir,
            self.bcsfuse_runtime,
            self.openclaw_root / 'profiles',
            self.openclaw_root / 'workspaces',
            self.openclaw_root / 'extensions',
            self.profile_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def run_bash(self, body, extra_env=None, check=True):
        env = os.environ.copy()
        env.update(
            PROJECT_ROOT=str(self.root),
            SCRIPT_DIR=str(self.root / 'singlebox'),
            DEP_DIR=str(self.dep_dir),
            LOG_DIR=str(self.log_dir),
            BCS_DIR=str(self.root / 'apps/bcs'),
            BCS_DATA_DIR=str(self.bcs_data),
            BCS_RUNTIME_CONFIG_DIR=str(self.bcs_config_dir),
            BCSFUSE_DIR=str(self.bcsfuse_dir),
            BCSFUSE_RUNTIME_DIR=str(self.bcsfuse_runtime),
            OPENCLAW_PROFILE_ROOT=str(self.openclaw_root / 'profiles'),
            OPENCLAW_PROFILE_PREFIX='',
            OPENCLAW_WORKSPACE_ROOT=str(self.openclaw_root / 'workspaces'),
            OPENCLAW_EXTENSIONS_ROOT=str(self.openclaw_root / 'extensions'),
            STANDALONE_OPENCLAW_ROOT=str(self.openclaw_root),
            STANDALONE_RUNTIME_DIR=str(self.dep_dir / 'standalone'),
        )
        if extra_env:
            env.update(extra_env)
        script = '\n'.join([
            'source ./singlebox/singlebox.sh',
            'apply_singlebox_mode_defaults',
            body,
        ])
        proc = subprocess.run(
            ['bash', '-c', script],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
        )
        if check and proc.returncode != 0:
            self.fail(
                f'Bash snippet failed (rc={proc.returncode}):\n'
                f'STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
            )
        return proc

    def write_dynamic_manifest(self, runtime='openclaw'):
        bot = {
            'profile': 'helper',
            'name': 'Helper',
            'summary': 'helper bot',
            'domains': 'utility',
            'skills': 'reply',
        }
        if runtime == 'openclaw':
            bot['source'] = 'helper'
            source_dir = self.profile_dir / 'helper'
            source_dir.mkdir(parents=True, exist_ok=True)
            for fname in ('AGENTS.md', 'IDENTITY.md', 'KNOWLEDGE.md'):
                (source_dir / fname).touch()
            manifest = {
                'version': 1,
                'name': 'dynamic-test',
                'port_start': 31001,
                'port_step': 10,
                'bots': [bot],
            }
        else:
            bot['runtime'] = {'type': 'rule', 'behavior': {'type': 'fixed', 'replies': ['ok']}}
            manifest = {'version': 2, 'name': 'dynamic-rule', 'bots': [bot]}
        (self.profile_dir / 'bots.json').write_text(json.dumps(manifest))

    # ---- bcs_clean ----

    def test_bcs_clean_removes_db_and_configs_and_preserves_other_files(self):
        for fname in ('bcs.db', 'bcs.db-shm', 'bcs.db-wal', 'unrelated.txt'):
            (self.bcs_data / fname).write_text(fname)
        for fname in ('bcs-config.toml', 'bcs-config-local.toml', 'catalog-labels.toml', 'keep.toml'):
            content = 'port = 21000\n' if fname.startswith('bcs-config') else fname
            (self.bcs_config_dir / fname).write_text(content)

        self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'clean_service bcs'
        )

        for fname in ('bcs.db', 'bcs.db-shm', 'bcs.db-wal'):
            self.assertFalse((self.bcs_data / fname).exists())
        self.assertTrue((self.bcs_data / 'unrelated.txt').exists())
        for fname in ('bcs-config.toml', 'bcs-config-local.toml', 'catalog-labels.toml'):
            self.assertFalse((self.bcs_config_dir / fname).exists())
        self.assertTrue((self.bcs_config_dir / 'keep.toml').exists())

    def test_bcs_clean_rejects_unsafe_paths(self):
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep')
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('keep')

        link_data = self.root / 'link_data'
        link_data.symlink_to(self.bcs_data)
        link_cfg = self.root / 'link_cfg'
        link_cfg.symlink_to(self.bcs_config_dir)

        unsafe_cases = [
            ('', str(self.bcs_config_dir)),
            ('/', str(self.bcs_config_dir)),
            (str(link_data), str(self.bcs_config_dir)),
            (str(self.bcs_data), ''),
            (str(self.bcs_data), '/'),
            (str(self.bcs_data), str(link_cfg)),
        ]
        stop_marker = self.root / 'bcs_stop_called'
        for data_dir, cfg_dir in unsafe_cases:
            stop_marker.unlink(missing_ok=True)
            proc = self.run_bash(
                f'BCS_DATA_DIR="{data_dir}"\n'
                f'BCS_RUNTIME_CONFIG_DIR="{cfg_dir}"\n'
                + ('unset DEP_DIR\n' if not data_dir else '')
                + f'bcs_stop() {{ touch "{stop_marker}"; return 0; }}\n'
                'clean_service bcs',
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0, msg=f'Expected failure for {data_dir!r}, {cfg_dir!r}')
            self.assertFalse(stop_marker.exists(), msg=f'bcs_stop ran before validating {data_dir!r}, {cfg_dir!r}')
        self.assertTrue(db.exists())
        self.assertTrue(cfg.exists())

    def test_bcs_frontend_and_bbs_demo_clean_preserve_sqlite_database(self):
        db = self.bcs_data / 'bcs.db'
        with sqlite3.connect(db) as conn:
            conn.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)')
            conn.execute("INSERT INTO messages (body) VALUES ('keep-me')")
            conn.commit()
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('port = 21000\n')

        self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'clean_service bcs_frontend'
        )
        self.assertFalse(cfg.exists())
        with sqlite3.connect(db) as conn:
            rows = conn.execute('SELECT body FROM messages').fetchall()
        self.assertEqual(rows, [('keep-me',)])

        cfg.write_text('port = 21000\n')
        self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bcsfuse_clean() { return 0; }\n'
            'clean_service bbs_demo'
        )
        self.assertFalse(cfg.exists())
        with sqlite3.connect(db) as conn:
            rows = conn.execute('SELECT body FROM messages').fetchall()
        self.assertEqual(rows, [('keep-me',)])

    def test_bcs_clean_refuses_when_port_remains_occupied_or_lsof_missing(self):
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-live-bcs')
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('port = 21000\n')

        # 1. bcs_stop returns 0, but BCS port is still listening -> must refuse DB deletion.
        proc_port = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_is_listening() { return 0; }\n'
            'port_listener_summary() { echo "foreign-bcs"; }\n'
            'clean_service bcs',
            check=False,
        )
        self.assertNotEqual(proc_port.returncode, 0)
        self.assertTrue(db.exists())
        self.assertTrue(cfg.exists())

        # 2. lsof missing -> cannot confirm BCS port stopped, must refuse DB deletion.
        proc_lsof = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'check_command() { [ "$1" != lsof ]; }\n'
            'clean_service bcs',
            check=False,
        )
        self.assertNotEqual(proc_lsof.returncode, 0)
        self.assertTrue(db.exists())
        self.assertTrue(cfg.exists())

    def test_bcs_clean_propagates_stop_failure(self):
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep')
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('port = 21000\n')

        proc = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 7; }\n'
            'clean_service bcs',
            check=False,
        )
        self.assertEqual(proc.returncode, 7)
        self.assertTrue(db.exists())
        self.assertTrue(cfg.exists())

    # ---- bots_clean / bots_reset_local_state ----

    def test_bots_dynamic_clean_preserves_profiles_sessions_and_workspaces(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_1","token":"t"}')
        workspace.mkdir(parents=True)
        (workspace / 'AGENTS.md').write_text('agent')
        bot_log = self.log_dir / 'helper.log'
        bot_log.write_text('log')

        self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'port_is_listening() { return 1; }\n'
            'bots_dynamic_stop_rule_host() { return 0; }\n'
            'clean_service bots'
        )
        # Routine clean bots preserves identities & workspaces to prevent duplicate registration.
        self.assertTrue(session.exists())
        self.assertTrue((workspace / 'AGENTS.md').exists())
        self.assertFalse(bot_log.exists())

        # Coordinated reset removes profiles, workspaces, and logs.
        bot_log.write_text('log2')
        self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'port_is_listening() { return 1; }\n'
            'bots_dynamic_stop_rule_host() { return 0; }\n'
            'bots_reset_local_state'
        )
        self.assertFalse(profile.exists())
        self.assertFalse(workspace.exists())
        self.assertFalse(bot_log.exists())

    def test_bots_dynamic_preflight_refuses_corrupt_session(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_1","token":""}')
        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_preflight_existing_sessions',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('unusable session', proc.stdout + proc.stderr)
        self.assertEqual(session.read_text(), '{"bot_uuid":"bot_1","token":""}')

    def test_bots_dynamic_clean_propagates_stop_failure(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        profile.mkdir(parents=True)
        workspace.mkdir(parents=True)

        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_stop() { return 1; }\n'
            'bots_reset_local_state',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(profile.exists())
        self.assertTrue(workspace.exists())

    def test_bots_dynamic_reset_checks_saved_openclaw_port_and_parent_symlinks(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_live"}')
        # Simulate port drift: manifest says 31001, but openclaw.json ran on 31999.
        (profile / 'openclaw.json').write_text(json.dumps({'gateway': {'port': 31999}}))
        workspace.mkdir(parents=True)

        # 1. Manifest port 31001 is free, but saved gateway port 31999 is still listening -> refuse.
        proc_saved_port = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_stop() { return 0; }\n'
            'port_is_listening() { [ "$1" = 31999 ]; }\n'
            'bots_reset_local_state',
            check=False,
        )
        self.assertNotEqual(proc_saved_port.returncode, 0)
        self.assertTrue(session.exists())
        self.assertTrue(workspace.exists())

        # 2. Symlinked parent root (OPENCLAW_PROFILE_ROOT) -> refuse to delete across symlink.
        real_root = self.root / 'real_profiles_root'
        (real_root / 'helper').mkdir(parents=True)
        (real_root / 'helper' / 'keep.txt').write_text('keep')
        linked_root = self.root / 'linked_profiles_root'
        linked_root.symlink_to(real_root)
        proc_parent_link = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{linked_root}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bots_reset_local_state',
            check=False,
        )
        self.assertNotEqual(proc_parent_link.returncode, 0)
        self.assertTrue((real_root / 'helper' / 'keep.txt').exists())

    def test_bots_dynamic_clean_canonicalizes_equivalent_paths_and_legacy_lifecycle(self):
        self.write_dynamic_manifest('rule')
        # Add legacy "lifecycle": "resident" field to verify old manifests can still stop/reset.
        manifest_path = self.profile_dir / 'bots.json'
        data = json.loads(manifest_path.read_text())
        data['bots'][0]['lifecycle'] = 'resident'
        manifest_path.write_text(json.dumps(data))

        fake_bin = self.root / 'bin' / 'bcs-rule-bot'
        fake_bin.parent.mkdir(parents=True, exist_ok=True)
        fake_bin.write_text('#!/usr/bin/env bash\ntrap "exit 0" TERM INT\nwhile true; do sleep 1; done\n')
        fake_bin.chmod(0o755)

        link_dir = self.root / 'manifest_link'
        link_dir.symlink_to(self.profile_dir)

        for clean_spelling in (f'{self.profile_dir}/', str(link_dir)):
            with self.subTest(clean_spelling=clean_spelling):
                profile = self.openclaw_root / 'profiles' / 'helper'
                (profile / '.bcs').mkdir(parents=True, exist_ok=True)
                session = profile / '.bcs' / 'session.json'
                session.write_text('{"bot_uuid":"bot_rule"}')

                child = subprocess.Popen(
                    [
                        str(fake_bin), 'run',
                        '--manifest', str(manifest_path),
                        '--bcs-url', 'ws://127.0.0.1:21000/ws/bot',
                        '--profile-root', str(self.openclaw_root / 'profiles'),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self.addCleanup(lambda p=child: (p.kill() if p.poll() is None else None, p.wait()))
                pid_out = self.run_bash(
                    f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
                    'bots_dynamic_rule_pid_file'
                ).stdout.strip()
                Path(pid_out).write_text(f'{child.pid}\n')

                self.run_bash(
                    f'BOTS_PROFILE_DIR="{clean_spelling}"\n'
                    f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
                    f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
                    'OPENCLAW_PROFILE_PREFIX=""\n'
                    'bots_reset_local_state'
                )
                child.wait(timeout=5)
                self.assertIsNotNone(child.poll(), 'Rule host should have been stopped via canonical path')
                self.assertFalse(profile.exists())

    def test_default_bots_clean_and_reset_propagate_failures(self):
        pid_file = self.dep_dir / 'bcs_bots_stack.pid'
        pid_file.write_text('12345')
        plugin_src = self.root / 'apps/bcs/crates/plugins/openclaw-channel-bcn'
        plugin_src.mkdir(parents=True)
        plugin_link = self.openclaw_root / 'extensions' / 'openclaw-channel-bcn'
        plugin_link.symlink_to(plugin_src)

        proc_fail_stack = self.run_bash(
            f'BCS_BOTS_STACK_PID_FILE="{pid_file}"\n'
            f'OPENCLAW_EXTENSIONS_ROOT="{self.openclaw_root / "extensions"}"\n'
            'unset BOTS_PROFILE_DIR\n'
            'bots_run_stack_script() { return 1; }\n'
            'clean_service bots',
            check=False,
        )
        self.assertNotEqual(proc_fail_stack.returncode, 0)
        self.assertTrue(pid_file.exists())
        self.assertTrue(plugin_link.is_symlink())

        # clean_service bots calls clean-bots and preserves the plugin symlink.
        self.run_bash(
            f'BCS_BOTS_STACK_PID_FILE="{pid_file}"\n'
            f'OPENCLAW_EXTENSIONS_ROOT="{self.openclaw_root / "extensions"}"\n'
            'unset BOTS_PROFILE_DIR\n'
            'bots_run_stack_script() { [ "$1" = clean-bots ]; }\n'
            'clean_service bots'
        )
        self.assertFalse(pid_file.exists())
        self.assertTrue(plugin_link.is_symlink())

        # bots_reset_local_state calls reset-bots and removes the owned plugin symlink.
        pid_file.write_text('12345')
        proc_fail_symlink = self.run_bash(
            f'BCS_BOTS_STACK_PID_FILE="{pid_file}"\n'
            f'OPENCLAW_EXTENSIONS_ROOT="{self.openclaw_root / "extensions"}"\n'
            'unset BOTS_PROFILE_DIR\n'
            'bots_run_stack_script() { [ "$1" = reset-bots ]; }\n'
            'remove_owned_bcn_plugin_symlink() { return 1; }\n'
            'bots_reset_local_state',
            check=False,
        )
        self.assertNotEqual(proc_fail_symlink.returncode, 0)

        self.run_bash(
            f'BCS_BOTS_STACK_PID_FILE="{pid_file}"\n'
            f'OPENCLAW_EXTENSIONS_ROOT="{self.openclaw_root / "extensions"}"\n'
            'unset BOTS_PROFILE_DIR\n'
            'bots_run_stack_script() { [ "$1" = reset-bots ]; }\n'
            'bots_reset_local_state'
        )
        self.assertFalse(pid_file.exists())
        self.assertFalse(plugin_link.is_symlink())

    # ---- bcsfuse_clean ----

    def test_bcsfuse_clean_preserves_hidden_files_and_isolates_standalone_legacy_data(self):
        for standalone_mode in ('true', 'false'):
            with self.subTest(standalone_mode=standalone_mode):
                runtime_data = self.bcsfuse_runtime / 'data'
                legacy_data = self.bcsfuse_dir / 'data'
                logs_dir = self.bcsfuse_runtime / 'logs'
                pids_dir = self.bcsfuse_runtime / 'pids'
                for d in (runtime_data, legacy_data, logs_dir, pids_dir):
                    d.mkdir(parents=True, exist_ok=True)
                (runtime_data / 'index.db').write_text('db')
                (runtime_data / '.keep').write_text('hidden')
                (legacy_data / 'old.db').write_text('old')
                (legacy_data / '.keep').write_text('hidden-legacy')
                (logs_dir / 'bcsfuse.log').write_text('log')
                (pids_dir / 'open_core.pid').write_text('999')

                self.run_bash(
                    f'STANDALONE_MODE={standalone_mode}\n'
                    f'BCSFUSE_DIR="{self.bcsfuse_dir}"\n'
                    f'BCSFUSE_RUNTIME_DIR="{self.bcsfuse_runtime}"\n'
                    'stop_process_if_owned() { return 0; }\n'
                    'stop_port_processes_if_owned() { return 0; }\n'
                    'require_port_available_after_owned_stop() { return 0; }\n'
                    'clean_service bcsfuse'
                )
                self.assertFalse((runtime_data / 'index.db').exists())
                self.assertEqual((runtime_data / '.keep').read_text(), 'hidden')
                if standalone_mode == 'true':
                    self.assertTrue((legacy_data / 'old.db').exists())
                else:
                    self.assertFalse((legacy_data / 'old.db').exists())
                self.assertEqual((legacy_data / '.keep').read_text(), 'hidden-legacy')
                self.assertFalse((logs_dir / 'bcsfuse.log').exists())
                self.assertFalse((pids_dir / 'open_core.pid').exists())

    def test_bcsfuse_clean_rejects_symlinks_unreadable_dirs_and_stop_failure(self):
        runtime_data = self.bcsfuse_runtime / 'data'
        runtime_data.mkdir(parents=True, exist_ok=True)
        db = runtime_data / 'index.db'
        db.write_text('keep')

        # 1. Stop failure propagates and preserves data.
        proc_stop = self.run_bash(
            f'BCSFUSE_DIR="{self.bcsfuse_dir}"\n'
            f'BCSFUSE_RUNTIME_DIR="{self.bcsfuse_runtime}"\n'
            'bcsfuse_stop() { return 1; }\n'
            'clean_service bcsfuse',
            check=False,
        )
        self.assertNotEqual(proc_stop.returncode, 0)
        self.assertTrue(db.exists())

        # 2. Symlinked data directory is refused.
        real_dir = self.root / 'real_data'
        real_dir.mkdir(exist_ok=True)
        (real_dir / 'target.db').write_text('keep')
        shutil.rmtree(runtime_data)
        runtime_data.symlink_to(real_dir)
        proc_symlink = self.run_bash(
            f'BCSFUSE_DIR="{self.bcsfuse_dir}"\n'
            f'BCSFUSE_RUNTIME_DIR="{self.bcsfuse_runtime}"\n'
            'bcsfuse_stop() { return 0; }\n'
            'clean_service bcsfuse',
            check=False,
        )
        self.assertNotEqual(proc_symlink.returncode, 0)
        self.assertTrue((real_dir / 'target.db').exists())
        runtime_data.unlink()

        # 3. Unreadable directory is refused (when non-root).
        runtime_data.mkdir()
        (runtime_data / 'locked.db').write_text('keep')
        runtime_data.chmod(0o000)
        try:
            if os.geteuid() != 0:
                proc_unreadable = self.run_bash(
                    f'BCSFUSE_DIR="{self.bcsfuse_dir}"\n'
                    f'BCSFUSE_RUNTIME_DIR="{self.bcsfuse_runtime}"\n'
                    'bcsfuse_stop() { return 0; }\n'
                    'clean_service bcsfuse',
                    check=False,
                )
                self.assertNotEqual(proc_unreadable.returncode, 0)
        finally:
            runtime_data.chmod(0o755)
        self.assertTrue((runtime_data / 'locked.db').exists())

    # ---- all_clean & bbs_demo_clean ----

    def test_all_clean_includes_bcsfuse_and_propagates_failure(self):
        events = self.root / 'events.log'
        proc = self.run_bash(
            f'EVENTS="{events}"\n'
            'bcs_clean_preflight() { echo preflight:bcs >> "$EVENTS"; }\n'
            'bcs_clean_delete_files() { echo clean:bcs >> "$EVENTS"; return 1; }\n'
            'bots_reset_local_state() { echo reset:bots >> "$EVENTS"; }\n'
            'for svc in "${STOP_ORDER[@]}"; do\n'
            '  if [ "$svc" != bcs ]; then\n'
            '    eval "${svc}_clean() { echo clean:$svc >> \\"$EVENTS\\"; }"\n'
            '  fi\n'
            'done\n'
            'all_clean',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        called = events.read_text().splitlines()
        self.assertIn('preflight:bcs', called)
        self.assertIn('clean:bcsfuse', called)
        self.assertIn('clean:bcs', called)
        self.assertIn('reset:bots', called)
        self.assertIn('clean:baas', called)
        self.assertLess(called.index('preflight:bcs'), called.index('reset:bots'))
        self.assertLess(called.index('reset:bots'), called.index('clean:bcs'))

    def test_bcs_bots_clean_and_all_clean_preserve_bots_when_bcs_preflight_fails(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        workspace.mkdir(parents=True)
        (workspace / 'MEMORY.md').write_text('keep-memory')
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-db')

        for cmd in ('bcs_bots_clean', 'all_clean'):
            with self.subTest(cmd=cmd):
                proc = self.run_bash(
                    f'BCS_DATA_DIR="{self.bcs_data}"\n'
                    f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
                    f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
                    f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
                    'OPENCLAW_PROFILE_PREFIX=""\n'
                    f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
                    'bcs_stop() { return 0; }\n'
                    'port_is_listening() { [ "$1" = "${BCS_PORT}" ]; }\n'
                    'bcsfuse_clean() { return 0; }\n'
                    'frontend_clean() { return 0; }\n'
                    'gateway_clean() { return 0; }\n'
                    'demo_bot_clean() { return 0; }\n'
                    'backend_clean() { return 0; }\n'
                    'baas_clean() { return 0; }\n'
                    f'{cmd}',
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertTrue(session.exists(), f'{cmd} must not delete bot sessions when BCS preflight fails')
                self.assertTrue((workspace / 'MEMORY.md').exists())
                self.assertTrue(db.exists(), f'{cmd} must not delete bcs.db when BCS preflight fails')

    def test_bcs_clean_checks_persisted_port_from_generated_config(self):
        db = self.bcs_data / 'bcs.db'
        db.write_text('live-db')
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('port = 21001\n[redis]\nport = 6379\n')

        # Omitting --bcs-port leaves BCS_PORT=21000, which is idle, but persisted
        # port 21001 is still occupied -> bcs_clean must refuse to delete bcs.db.
        proc = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'BCS_PORT=21000\n'
            'bcs_stop() { return 0; }\n'
            'stop_port_processes_if_owned() { return 0; }\n'
            'port_is_listening() { [ "$1" = "21001" ]; }\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(db.exists())

        # Corrupt persisted top-level port must fail closed before deleting bcs.db.
        cfg.write_text('port = "not-a-port"\n')
        proc_corrupt = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'BCS_PORT=21000\n'
            'bcs_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc_corrupt.returncode, 0)
        self.assertIn('unreadable persisted port', proc_corrupt.stdout + proc_corrupt.stderr)
        self.assertTrue(db.exists())

    def test_clean_bcs_bots_accepts_profile_dir_and_dynamic_hint_includes_profile_dir(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        (profile / '.bcs' / 'session.json').write_text('{corrupt')

        # Preflight error hint must include --profile-dir so the suggested command is reachable.
        proc_hint = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_preflight_existing_sessions',
            check=False,
        )
        self.assertNotEqual(proc_hint.returncode, 0)
        self.assertIn(f'clean bcs_bots --profile-dir {self.profile_dir}', proc_hint.stdout + proc_hint.stderr)

        # CLI whitelist must accept `clean bcs_bots --profile-dir <dir>` and reset both.
        db = self.standalone_runtime / 'bcs_data' / 'bcs.db'
        db.parent.mkdir(parents=True, exist_ok=True)
        db.write_text('db')
        env = os.environ.copy()
        env.update(
            STANDALONE_RUNTIME_DIR=str(self.standalone_runtime),
            STANDALONE_OPENCLAW_ROOT=str(self.openclaw_root),
            BCS_PORT='39991',
        )
        proc_cli = subprocess.run(
            ['bash', './singlebox/singlebox.sh', 'clean', 'bcs_bots', '--profile-dir', str(self.profile_dir)],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(proc_cli.returncode, 0, proc_cli.stdout + proc_cli.stderr)
        self.assertFalse(profile.exists())
        self.assertFalse(db.exists())

    def test_bots_clean_preserves_attached_claude_runtime_while_reset_removes_it(self):
        self.write_dynamic_manifest('openclaw')
        called = self.root / 'hybrid_called.log'
        self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'CALLED="{called}"\n'
            'hybrid_clean_attached_claude_runtime() { echo hybrid >> "$CALLED"; }\n'
            'bots_dynamic_stop() { return 0; }\n'
            'bots_clean'
        )
        self.assertFalse(called.exists(), 'bots_clean must not remove attached Claude runtime')

        self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'CALLED="{called}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'hybrid_clean_attached_claude_runtime() { echo hybrid >> "$CALLED"; }\n'
            'bots_dynamic_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bots_reset_local_state'
        )
        self.assertEqual(called.read_text().strip(), 'hybrid')

    def test_removed_rule_bot_host_is_still_stopped_and_live_pid_is_preserved_on_stop_failure(self):
        fake_bin = self.root / 'fake-bcs-rule-bot'
        fake_bin.write_text('#!/usr/bin/env bash\nsleep 60\n')
        fake_bin.chmod(0o755)
        # Start rule host under a manifest, then switch manifest to openclaw-only (rule bot removed).
        self.write_dynamic_manifest('rule')
        manifest_path = self.profile_dir / 'bots.json'
        child = subprocess.Popen(
            [
                str(fake_bin), 'run',
                '--manifest', str(manifest_path),
                '--bcs-url', 'ws://127.0.0.1:21000/ws/bot',
                '--profile-root', str(self.openclaw_root / 'profiles'),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (child.kill() if child.poll() is None else None, child.wait()))
        pid_file = Path(self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            'bots_dynamic_rule_pid_file'
        ).stdout.strip())
        pid_file.write_text(f'{child.pid}\n')

        # Rewrite manifest without any rule bot.
        self.write_dynamic_manifest('openclaw')

        # If stop fails, bots_dynamic_clean must fail and preserve the live PID file.
        proc_fail = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
            'bots_dynamic_stop_rule_host() { return 1; }\n'
            'bots_dynamic_clean',
            check=False,
        )
        self.assertNotEqual(proc_fail.returncode, 0)
        self.assertTrue(pid_file.exists())

        # Real bots_dynamic_clean stops the orphaned rule host even though manifest has no rule bot.
        self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
            'port_is_listening() { return 1; }\n'
            'bots_dynamic_clean'
        )
        child.wait(timeout=5)
        self.assertIsNotNone(child.poll(), 'Orphaned rule host must be stopped even after removal from manifest')
        self.assertFalse(pid_file.exists())

    def test_path_is_safe_cleanup_target_rejects_dotdot_components(self):
        proc = self.run_bash(
            f'path_is_safe_cleanup_target "{self.root}/a/../b" "{self.root}"',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)

    def test_all_clean_preserves_bcs_db_when_bots_clean_fails(self):
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-when-bots-fail')
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('port = 21000\n')
        proc = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bcsfuse_clean() { return 0; }\n'
            'bots_reset_local_state() { return 1; }\n'
            'all_clean',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(db.exists())
        self.assertTrue(cfg.exists())

    def test_bare_clean_without_target_is_rejected(self):
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep')
        env = os.environ.copy()
        env.update(
            BCS_DATA_DIR=str(self.bcs_data),
            STANDALONE_RUNTIME_DIR=str(self.standalone_runtime),
            STANDALONE_OPENCLAW_ROOT=str(self.openclaw_root),
        )
        proc = subprocess.run(
            ['bash', './singlebox/singlebox.sh', 'clean'],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('explicit target', proc.stdout + proc.stderr)
        self.assertTrue(db.exists())

    def test_bbs_demo_clean_propagates_failure(self):
        events = self.root / 'bbs_events.log'
        proc = self.run_bash(
            f'EVENTS="{events}"\n'
            'bcs_clean_config() { echo clean:bcs_config >> "$EVENTS"; }\n'
            'for svc in "${BBS_DEMO_STOP_ORDER[@]}"; do\n'
            '  if [ "$svc" = bcsfuse ]; then\n'
            '    eval "${svc}_clean() { echo clean:$svc >> \\"$EVENTS\\"; return 1; }"\n'
            '  elif [ "$svc" != bcs ]; then\n'
            '    eval "${svc}_clean() { echo clean:$svc >> \\"$EVENTS\\"; }"\n'
            '  fi\n'
            'done\n'
            'bbs_demo_clean',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        called = events.read_text().splitlines()
        self.assertIn('clean:bcsfuse', called)
        self.assertIn('clean:bcs_config', called)

    # ---- stop / restart preserve data ----

    def test_stop_and_restart_preserve_db_configs_and_bot_data(self):
        db = self.bcs_data / 'bcs.db'
        db.write_text('bcs-db')
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('port = 21000\n')

        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        workspace.mkdir(parents=True)
        (workspace / 'AGENTS.md').write_text('agent')

        self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'stop_port_processes_if_owned() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bcs_start() { return 0; }\n'
            'bots_dynamic_start() { return 0; }\n'
            'stop_service bcs\n'
            'restart_service bcs\n'
            'stop_service bots\n'
            'restart_service bots\n'
        )
        self.assertEqual(db.read_text(), 'bcs-db')
        self.assertEqual(cfg.read_text(), 'port = 21000\n')
        self.assertEqual(session.read_text(), '{"bot_uuid":"bot_keep","token":"tok"}')
        self.assertTrue((workspace / 'AGENTS.md').exists())

    # ---- R4 review regression tests ----

    def test_standalone_sh_clean_bots_and_bare_clean(self):
        self.write_dynamic_manifest('openclaw')
        db = self.standalone_runtime / 'bcs_data' / 'bcs.db'
        db.parent.mkdir(parents=True, exist_ok=True)
        db.write_text('keep-db')
        profile = self.openclaw_root / 'profiles' / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        custom = self.openclaw_root / 'workspaces' / 'helper' / 'custom.txt'
        custom.parent.mkdir(parents=True)
        custom.write_text('custom-note')

        env = os.environ.copy()
        env.update(
            STANDALONE_RUNTIME_DIR=str(self.standalone_runtime),
            STANDALONE_OPENCLAW_ROOT=str(self.openclaw_root),
            BCS_PORT='39992',
        )

        # Bare `standalone.sh clean` without target must be rejected just like `singlebox.sh clean`.
        for entry in ('./singlebox/standalone.sh', './singlebox/singlebox.sh'):
            proc_bare = subprocess.run(
                ['bash', entry, 'clean'],
                cwd=self.root,
                env=env,
                text=True,
                capture_output=True,
            )
            self.assertNotEqual(proc_bare.returncode, 0, f'{entry} clean must fail without target')
            self.assertIn('explicit target', proc_bare.stdout + proc_bare.stderr)
            self.assertEqual(db.read_text(), 'keep-db')
            self.assertEqual(custom.read_text(), 'custom-note')

        # `standalone.sh clean bots --profile-dir ...` must only clean logs, preserving DB/sessions/custom files.
        for entry in ('./singlebox/standalone.sh', './singlebox/singlebox.sh'):
            proc_bots = subprocess.run(
                ['bash', entry, 'clean', 'bots', '--profile-dir', str(self.profile_dir)],
                cwd=self.root,
                env=env,
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc_bots.returncode, 0, proc_bots.stdout + proc_bots.stderr)
            self.assertEqual(db.read_text(), 'keep-db')
            self.assertEqual(session.read_text(), '{"bot_uuid":"bot_keep","token":"tok"}')
            self.assertEqual(custom.read_text(), 'custom-note')

    def test_same_repo_other_service_on_saved_port_is_not_killed(self):
        # Start a real TCP listener in the same checkout (PROJECT_ROOT) running python3 (not bcs or openclaw).
        import socket
        server = subprocess.Popen(
            [
                'python3',
                '-c',
                (
                    'import socket, sys, time; '
                    's = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); '
                    's.bind(("127.0.0.1", 0)); s.listen(1); '
                    'print(s.getsockname()[1], flush=True); '
                    'time.sleep(60)'
                ),
            ],
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.addCleanup(lambda: (
            server.kill() if server.poll() is None else None,
            server.wait(),
            server.stdout.close() if server.stdout else None,
        ))
        port = int(server.stdout.readline().strip())
        port_probe_stub = (
            f'port_listening_pids() {{\n'
            f'  if [ "$1" = "{port}" ]; then printf "%s\\n" "{server.pid}"; return 0; fi\n'
            f'  return 1\n'
            f'}}\n'
        )

        # 1) BCS persisted port reused by another same-repo service: must NOT kill python3, must fail & keep DB.
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-bcs-db')
        (self.bcs_config_dir / 'bcs-config.toml').write_text(f'port = {port}\n')
        proc_bcs = self.run_bash(
            f'BCS_PORT=39993\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            f'{port_probe_stub}'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc_bcs.returncode, 0)
        self.assertIn('command does not match expected service', proc_bcs.stdout + proc_bcs.stderr)
        self.assertIsNone(server.poll(), 'Same-repo non-BCS listener on persisted port must not be killed')
        self.assertTrue(db.exists())

        # 2) Dynamic bot saved_port reused by another same-repo service: must NOT kill python3, must fail & keep profile.
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        profile.mkdir(parents=True, exist_ok=True)
        (profile / 'openclaw.json').write_text(json.dumps({'gateway': {'port': port}}))
        proc_bot = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            f'{port_probe_stub}'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertNotEqual(proc_bot.returncode, 0)
        self.assertIn('command does not match expected service', proc_bot.stdout + proc_bot.stderr)
        self.assertIsNone(server.poll(), 'Same-repo non-OpenClaw listener on saved port must not be killed')
        self.assertTrue((profile / 'openclaw.json').exists())

        # 3) Corrupted openclaw.json and out-of-range saved port (> 65535) must fail-closed.
        for bad_content in ('{not-json', json.dumps({'gateway': {'port': 70000}})):
            (profile / 'openclaw.json').write_text(bad_content)
            proc_bad = self.run_bash(
                f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
                f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
                'OPENCLAW_PROFILE_PREFIX=""\n'
                f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
                'bots_dynamic_reset',
                check=False,
            )
            self.assertNotEqual(proc_bad.returncode, 0)
            self.assertTrue((profile / 'openclaw.json').exists())

    def test_bots_reset_preserves_claude_workspace_when_preflight_fails(self):
        self.write_dynamic_manifest('openclaw')
        claude_ws = self.root / 'claude_ws'
        claude_ws.mkdir(parents=True)
        (claude_ws / 'keep.md').write_text('keep-claude')
        claude_state = self.dep_dir / 'claude_bots_state.json'
        claude_state.write_text(json.dumps({
            'bots_profile_dir': str(self.profile_dir),
            'workspace': str(claude_ws),
            'claude_config_dir': '',
        }))
        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            f'CLAUDE_BOTS_STATE_FILE="{claude_state}"\n'
            'bots_dynamic_stop() { return 0; }\n'
            'port_is_listening() { return 0; }\n'
            'bots_reset_local_state',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual((claude_ws / 'keep.md').read_text(), 'keep-claude')
        self.assertTrue(claude_state.exists())

    def test_coordinated_reset_cleans_provider_state_locally_without_waiting_for_bcs(self):
        provider_state = self.dep_dir / 'bcs_baas_provider_state.json'
        provider_state.write_text('{"bot_id":"prov_1"}')
        proc = self.run_bash(
            f'BCS_BAAS_PROVIDER_STATE_FILE="{provider_state}"\n'
            f'BCS_BAAS_PROVIDER_PID_FILE="{self.dep_dir / "prov.pid"}"\n'
            'BCS_BAAS_PROVIDER_PORT=39994\n'
            'BCS_BAAS_PROVIDER_LOCAL_ONLY=1\n'
            'stop_port_processes_if_owned() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bcs_ready() { echo "UNEXPECTED_BCS_READY" >&2; return 99; }\n'
            'bcs_baas_provider_clean',
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn('UNEXPECTED_BCS_READY', proc.stderr)
        self.assertFalse(provider_state.exists())

    def test_bots_dynamic_reset_fails_closed_without_lsof(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        (profile / '.bcs' / 'session.json').write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'check_command() { [ "$1" = lsof ] && return 1; command -v "$1" >/dev/null 2>&1; }\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('lsof', proc.stdout + proc.stderr)
        self.assertTrue((profile / '.bcs' / 'session.json').exists())

    def test_symlink_parent_with_real_standalone_openclaw_root_is_allowed(self):
        self.write_dynamic_manifest('openclaw')
        real_parent = self.root / 'real_parent'
        real_root = real_parent / 'real_standalone_root'
        profile = real_root / 'profiles' / 'helper'
        ws = real_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        (profile / '.bcs' / 'session.json').write_text('{"bot_uuid":"bot_1","token":"tok"}')
        ws.mkdir(parents=True)
        symlink_parent = self.root / 'symlink_parent'
        symlink_parent.symlink_to(real_parent)
        via_link_root = symlink_parent / 'real_standalone_root'

        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'STANDALONE_OPENCLAW_ROOT="{via_link_root}"\n'
            f'OPENCLAW_PROFILE_ROOT="{via_link_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{via_link_root / "workspaces"}"\n'
            'bots_dynamic_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bots_dynamic_reset',
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(profile.exists())
        self.assertFalse(ws.exists())

    def test_rule_host_pid_found_across_different_profile_dir_spellings(self):
        fake_bin = self.root / 'fake-bcs-rule-bot'
        fake_bin.write_text('#!/usr/bin/env bash\nsleep 60\n')
        fake_bin.chmod(0o755)
        self.write_dynamic_manifest('rule')
        manifest_path = self.profile_dir / 'bots.json'
        child = subprocess.Popen(
            [
                str(fake_bin), 'run',
                '--manifest', str(manifest_path),
                '--bcs-url', 'ws://127.0.0.1:21000/ws/bot',
                '--profile-root', str(self.openclaw_root / 'profiles'),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (child.kill() if child.poll() is None else None, child.wait()))

        # Record PID under a historical spelling with trailing slash (DIR/).
        old_key = self.run_bash(
            f'bots_dynamic_group_key_for_dir "{self.profile_dir}/"'
        ).stdout.strip()
        old_pid_file = self.dep_dir / f'bots_{old_key}_rule.pid'
        old_pid_file.write_text(f'{child.pid}\n')

        # Clean using a third spelling (./profile_dir) relative to PROJECT_ROOT.
        rel_dir = f'./{self.profile_dir.relative_to(self.root)}'
        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{rel_dir}"\n'
            f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
            'bots_dynamic_clean',
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        child.wait(timeout=5)
        self.assertIsNotNone(child.poll(), 'Old rule host must be stopped regardless of profile-dir spelling')
        self.assertFalse(old_pid_file.exists())

    def test_profile_switched_from_openclaw_to_rule_still_checks_saved_openclaw_port(self):
        self.write_dynamic_manifest('rule')
        profile = self.openclaw_root / 'profiles' / 'helper'
        profile.mkdir(parents=True, exist_ok=True)
        (profile / 'openclaw.json').write_text(json.dumps({'gateway': {'port': 39876}}))
        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'stop_port_processes_if_owned() { return 0; }\n'
            'port_is_listening() { [ "$1" = "39876" ]; }\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('39876', proc.stdout + proc.stderr)
        self.assertTrue((profile / 'openclaw.json').exists())

    def test_mixed_group_with_purged_ephemeral_bot_preserves_resident_and_db(self):
        src_res = self.profile_dir / 'res'
        src_eph = self.profile_dir / 'eph'
        for d in (src_res, src_eph):
            d.mkdir(parents=True, exist_ok=True)
            for fname in ('AGENTS.md', 'IDENTITY.md', 'KNOWLEDGE.md'):
                (d / fname).write_text('content')
        manifest = {
            'version': 2,
            'name': 'mixed-group',
            'port_start': 31200,
            'port_step': 10,
            'bots': [
                {
                    'source': 'res',
                    'profile': 'res_bot',
                    'name': 'Resident',
                    'summary': 'Resident bot',
                    'domains': 'ops',
                    'skills': 'ops',
                    'lifecycle': 'resident',
                },
                {
                    'source': 'eph',
                    'profile': 'eph_bot',
                    'name': 'Ephemeral',
                    'summary': 'Ephemeral bot',
                    'domains': 'ops',
                    'skills': 'ops',
                    'lifecycle': 'ephemeral',
                },
            ],
        }
        (self.profile_dir / 'bots.json').write_text(json.dumps(manifest))

        # State after legacy `purge bots`: resident has valid session, ephemeral session was removed.
        res_session = self.openclaw_root / 'profiles' / 'res_bot' / '.bcs' / 'session.json'
        res_session.parent.mkdir(parents=True)
        res_session.write_text('{"bot_uuid":"bot_res_keep","token":"tok_res"}')
        onboarded = self.root / 'onboarded.log'

        proc_ok = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'ONBOARDED="{onboarded}"\n'
            'bcs_cli_path() { printf "%s\\n" "/bin/true"; }\n'
            'bots_dynamic_onboard() { echo "mode=${1:-all}" >> "$ONBOARDED"; }\n'
            'bots_dynamic_preflight_existing_sessions',
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
        self.assertEqual(onboarded.read_text().strip(), 'mode=existing')

        # Corrupted ephemeral session must still be rejected.
        eph_session = self.openclaw_root / 'profiles' / 'eph_bot' / '.bcs' / 'session.json'
        eph_session.parent.mkdir(parents=True)
        eph_session.write_text('{corrupt')
        proc_corrupt = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_preflight_existing_sessions',
            check=False,
        )
        self.assertNotEqual(proc_corrupt.returncode, 0)

        # Missing resident session (when ephemeral has token) must still be rejected.
        res_session.unlink()
        eph_session.write_text('{"bot_uuid":"bot_eph_1","token":"tok_eph"}')
        proc_missing_res = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_preflight_existing_sessions',
            check=False,
        )
        self.assertNotEqual(proc_missing_res.returncode, 0)

    # ---- R7 review regression tests (F1-F6) ----

    def test_lsof_probe_error_rc2_fails_closed_and_preserves_data(self):
        fake_bin = self.root / 'fake_lsof_bin'
        fake_bin.mkdir(parents=True, exist_ok=True)
        lsof_stub = fake_bin / 'lsof'
        lsof_stub.write_text('#!/usr/bin/env bash\nexit 2\n')
        lsof_stub.chmod(0o755)
        extra_env = {'PATH': f'{fake_bin}:{os.environ.get("PATH", "")}'}

        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-on-lsof-rc2')
        cfg = self.bcs_config_dir / 'bcs-config.toml'
        cfg.write_text('port = 21000\n')

        proc_bcs = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_clean',
            extra_env=extra_env,
            check=False,
        )
        self.assertNotEqual(proc_bcs.returncode, 0)
        self.assertTrue(db.exists())
        self.assertTrue(cfg.exists())

        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        workspace.mkdir(parents=True)
        (workspace / 'MEMORY.md').write_text('keep-memory')

        proc_bots = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_reset',
            extra_env=extra_env,
            check=False,
        )
        self.assertNotEqual(proc_bots.returncode, 0)
        self.assertTrue(session.exists())
        self.assertTrue((workspace / 'MEMORY.md').exists())

    def test_bots_setup_propagates_auto_port_failures_inside_conditionals(self):
        for probe, message in (
            ('check_command() { return 1; }', 'lsof is required'),
            ('lsof() { return 2; }', 'probe failed'),
            ('lsof() { echo 123; }', 'exceeded 65535'),
        ):
            with self.subTest(message=message):
                proc = self.run_bash(
                    'setup_bcn_plugin() { :; }\n'
                    'BCS_BOT_PORT_AUTO=1 BOT1_PORT=65535\n'
                    'BCS_BOT_PORTS_FILE="$LOG_DIR/ports.env"\n'
                    f'{probe}\n'
                    'if bots_setup; then exit 0; else exit 1; fi',
                    check=False,
                )
                self.assertEqual(proc.returncode, 1)
                self.assertIn(message, proc.stdout + proc.stderr)
                self.assertFalse((self.log_dir / 'ports.env').exists())

    def test_dynamic_prereqs_never_reports_a_failed_probe_as_free(self):
        self.write_dynamic_manifest()
        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            'check_bcs_cli_binary() { :; }\n'
            'check_openclaw_installed() { :; }\n'
            'bcn_plugin_mode() { echo npm; }\n'
            'port_is_listening() { return 2; }\n'
            'bots_dynamic_prereqs',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('probe exit=2', proc.stdout + proc.stderr)
        self.assertNotIn('31001 available', proc.stdout + proc.stderr)

    def test_gateway_stop_tolerates_foreign_listener_but_propagates_probe_error(self):
        proc = self.run_bash(
            'set -e\n'
            'port_listening_pids() { echo "$$"; }\n'
            'process_cwd() { echo /outside; }\n'
            'stop_matching_processes_if_owned() { :; }\n'
            'gateway_stop\n'
            'port_listening_pids() { return 2; }\n'
            'stop_port_processes_if_owned 8889 "$PROJECT_ROOT" gateway',
            check=False,
        )
        self.assertIn('outside this checkout', proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, 2)

    def test_gateway_title_requires_exact_state_directory(self):
        self.write_dynamic_manifest()
        profile = self.openclaw_root / 'profiles' / 'helper'
        for state in [None, str(profile) + ' other', str(profile)]:
            with self.subTest(state=state):
                env = {'PATH': os.environ['PATH']}
                if state:
                    env.update(OPENCLAW_STATE_DIR=state, OPENCLAW_CONFIG_PATH=state + '/openclaw.json')
                with subprocess.Popen(
                    ['node', '-e', 'process.title="openclaw-gateway";console.log("ready");setTimeout(()=>{},30000)',
                     '--', '--profile', 'helper', 'gateway', 'run'],
                    cwd=self.root, env=env, stdout=subprocess.PIPE, text=True,
                ) as child:
                    try:
                        self.assertEqual(child.stdout.readline().strip(), 'ready')
                        proc = self.run_bash(
                            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
                            f'port_listening_pids() {{ echo {child.pid}; }}\n'
                            'bots_dynamic_config_matches() { return 0; }\n'
                            'terminate_process() { echo "would stop $1"; }\n'
                            'bots_dynamic_stop',
                            check=False,
                        )
                        output = proc.stdout + proc.stderr
                        if state == str(profile):
                            self.assertEqual(proc.returncode, 0, output)
                            self.assertIn(f'would stop {child.pid}', output)
                        else:
                            self.assertNotEqual(proc.returncode, 0)
                            self.assertIn('command does not match expected service', output)
                            self.assertNotIn('would stop', output)
                    finally:
                        child.kill()

    def test_zero_byte_whitespace_and_non_object_openclaw_json_fail_closed(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        (profile / '.bcs' / 'session.json').write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        workspace.mkdir(parents=True)

        for label, content in (
            ('zero-byte', ''),
            ('whitespace-only', '   \n\t  \n'),
            ('json-null', 'null'),
            ('json-array', '[]'),
        ):
            with self.subTest(case=label):
                (profile / 'openclaw.json').write_text(content)
                proc = self.run_bash(
                    f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
                    f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
                    'OPENCLAW_PROFILE_PREFIX=""\n'
                    f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
                    'bots_dynamic_stop() { return 0; }\n'
                    'port_is_listening() { return 1; }\n'
                    'bots_dynamic_reset',
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0, f'Expected {label} openclaw.json to fail closed')
                self.assertTrue((profile / '.bcs' / 'session.json').exists())
                self.assertTrue(workspace.exists())

    def test_same_repo_python_http_server_with_apps_bcs_arg_is_not_killed_as_bcs(self):
        (self.root / 'apps' / 'bcs').mkdir(parents=True, exist_ok=True)
        # Find an ephemeral free port, then run `python3 -m http.server --directory apps/bcs`.
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]

        server = subprocess.Popen(
            ['python3', '-m', 'http.server', str(port), '--bind', '127.0.0.1', '--directory', 'apps/bcs'],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (server.kill() if server.poll() is None else None, server.wait()))
        # Wait until listening.
        import time
        for _ in range(30):
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1', port)) == 0:
                    break
            time.sleep(0.1)

        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-bcs-db')
        proc = self.run_bash(
            f'BCS_PORT={port}\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            f'port_listening_pids() {{ [ "$1" = "{port}" ] && {{ printf "%s\\n" "{server.pid}"; return 0; }}; return 1; }}\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('command does not match expected service', proc.stdout + proc.stderr)
        self.assertIsNone(server.poll(), 'python3 -m http.server --directory apps/bcs must NOT be stopped as BCS')
        self.assertTrue(db.exists())

    def test_other_profile_openclaw_is_not_stopped_and_cleanup_fails_closed(self):
        # Start a fake same-repo openclaw listener with `--profile other`.
        listener_code = (
            'import socket, time; '
            's = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); '
            's.bind(("127.0.0.1", 0)); s.listen(1); '
            'print(s.getsockname()[1], flush=True); '
            'time.sleep(60)'
        )
        other_oc = subprocess.Popen(
            ['bash', '-c', 'exec -a openclaw python3 -c "$1" -- --profile other gateway run', '_', listener_code],
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.addCleanup(lambda: (
            other_oc.kill() if other_oc.poll() is None else None,
            other_oc.wait(),
            other_oc.stdout.close() if other_oc.stdout else None,
        ))
        port = int(other_oc.stdout.readline().strip())

        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        (profile / '.bcs' / 'session.json').write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        (profile / 'openclaw.json').write_text(json.dumps({'gateway': {'port': port}}))
        workspace.mkdir(parents=True)

        # Exercise F1 ownership check on both manifest port (31001) and saved port without
        # relying on sandbox lsof TCP port resolution.
        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            f'port_listening_pids() {{ if [ "$1" = "31001" ] || [ "$1" = "{port}" ]; then printf "%s\\n" "{other_oc.pid}"; return 0; fi; return 1; }}\n'
            'bots_dynamic_config_matches() { return 0; }\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('command does not match expected service', proc.stdout + proc.stderr)
        self.assertIsNone(other_oc.poll(), 'OpenClaw with --profile other must NOT be stopped when resetting helper')
        self.assertTrue((profile / '.bcs' / 'session.json').exists())
        self.assertTrue(workspace.exists())

    def test_rule_host_with_spaces_in_paths_matches_and_stops(self):
        fake_bin = self.root / 'Team Bin' / 'bcs-rule-bot'
        fake_bin.parent.mkdir(parents=True, exist_ok=True)
        fake_bin.write_text('#!/usr/bin/env bash\ntrap "exit 0" TERM INT\nwhile true; do sleep 1; done\n')
        fake_bin.chmod(0o755)

        spaced_manifest_dir = self.root / 'Team Alpha'
        spaced_manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            'version': 2,
            'name': 'spaced-rule',
            'bots': [{
                'profile': 'helper',
                'name': 'Helper',
                'summary': 'helper bot',
                'domains': 'utility',
                'skills': 'reply',
                'runtime': {'type': 'rule', 'behavior': {'type': 'fixed', 'replies': ['ok']}},
            }],
        }
        manifest_path = spaced_manifest_dir / 'bots.json'
        manifest_path.write_text(json.dumps(manifest))
        spaced_profile_root = self.root / 'My Profiles'
        spaced_profile_root.mkdir(parents=True, exist_ok=True)

        for force_ps in ('0', '1'):
            with self.subTest(force_ps_parse=force_ps):
                child = subprocess.Popen(
                    [
                        str(fake_bin), 'run',
                        '--manifest', str(manifest_path),
                        '--bcs-url', 'ws://127.0.0.1:21000/ws/bot',
                        '--profile-root', str(spaced_profile_root),
                        '--profile-prefix', '',
                        '--status-file', str(self.log_dir / 'status.json'),
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self.addCleanup(lambda p=child: (p.kill() if p.poll() is None else None, p.wait()))
                pid_file = Path(self.run_bash(
                    f'BOTS_PROFILE_DIR="{spaced_manifest_dir}"\n'
                    'bots_dynamic_rule_pid_file'
                ).stdout.strip())
                pid_file.write_text(f'{child.pid}\n')

                proc = self.run_bash(
                    f'BOTS_PROFILE_DIR="{spaced_manifest_dir}"\n'
                    f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
                    f'OPENCLAW_PROFILE_ROOT="{spaced_profile_root}"\n'
                    'OPENCLAW_PROFILE_PREFIX=""\n'
                    f'BOTS_RULE_FORCE_PS_PARSE={force_ps}\n'
                    'bots_dynamic_clean',
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                child.wait(timeout=5)
                self.assertIsNotNone(child.poll(), f'Rule host with spaces should stop (force_ps={force_ps})')
                self.assertFalse(pid_file.exists())

    def test_reset_preserves_profiles_used_by_historical_rule_host_on_another_port(self):
        self.write_dynamic_manifest('rule')
        profile_root = self.openclaw_root / 'profiles'
        session = profile_root / 'helper' / '.bcs' / 'session.json'
        session.parent.mkdir(parents=True)
        session.write_text('{}')
        fake_bin = self.root / 'fake-bcs-rule-bot'
        fake_bin.write_text('#!/usr/bin/env bash\nwhile true; do sleep 1; done\n')
        fake_bin.chmod(0o755)
        child = subprocess.Popen([
            str(fake_bin), 'run', '--manifest', str(self.profile_dir / 'bots.json'),
            '--bcs-url', 'ws://127.0.0.1:21001/ws/bot', '--profile-root', f'{profile_root}/',
        ])
        self.addCleanup(lambda: (child.kill() if child.poll() is None else None, child.wait()))
        legacy_pid = self.dep_dir / 'bots_legacy_rule.pid'
        legacy_pid.write_text(f'{child.pid}\n')
        setup = (
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
            'BCS_PORT=21000\n'
        )
        proc = self.run_bash(setup + 'bots_dynamic_reset', check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('--bcs-port', proc.stdout + proc.stderr)
        self.assertEqual(session.read_text(), '{}')

        # The same historical PID must not block an independent profile root.
        other = self.openclaw_root / 'other'
        (other / 'helper').mkdir(parents=True)
        self.run_bash(setup + f'OPENCLAW_PROFILE_ROOT="{other}"\nbots_dynamic_reset')
        self.assertFalse((other / 'helper').exists())
        self.assertIsNone(child.poll())
        self.assertEqual(legacy_pid.read_text().strip(), str(child.pid))

    def test_rule_pid_denied_signal_is_not_stale(self):
        setup = f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
        pid_file = Path(self.run_bash(setup + 'bots_dynamic_rule_pid_file').stdout.strip())
        pid_file.write_text(f'{os.getpid()}\n')
        proc = self.run_bash(setup + 'kill() { return 1; }\nbots_dynamic_stop_rule_host', check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(pid_file.read_text().strip(), str(os.getpid()))

    def test_other_instance_rule_host_is_not_stopped_and_pid_file_is_not_treated_as_stale(self):
        fake_bin = self.root / 'fake-bcs-rule-bot'
        fake_bin.write_text('#!/usr/bin/env bash\ntrap "exit 0" TERM INT\nwhile true; do sleep 1; done\n')
        fake_bin.chmod(0o755)
        self.write_dynamic_manifest('rule')
        manifest_path = self.profile_dir / 'bots.json'

        other_profile_root = self.root / 'other_instance_profiles'
        other_profile_root.mkdir(parents=True, exist_ok=True)
        other_child = subprocess.Popen(
            [
                str(fake_bin), 'run',
                '--manifest', str(manifest_path),
                '--bcs-url', 'ws://127.0.0.1:21999/ws/bot',
                '--profile-root', str(other_profile_root),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (other_child.kill() if other_child.poll() is None else None, other_child.wait()))

        # Case 1: Other instance's live PID sits in our canonical PID file -> must refuse,
        # keep the process alive, keep the PID file, and keep local bot data.
        profile = self.openclaw_root / 'profiles' / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        (profile / '.bcs' / 'session.json').write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        canon_pid = Path(self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            'bots_dynamic_rule_pid_file'
        ).stdout.strip())
        canon_pid.write_text(f'{other_child.pid}\n')

        proc_canon = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
            'BCS_PORT=21000\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertNotEqual(proc_canon.returncode, 0)
        self.assertIsNone(other_child.poll(), 'Another instance rule host must not be killed')
        self.assertTrue(canon_pid.exists(), 'Live non-matching PID file must not be removed as stale')
        self.assertTrue((profile / '.bcs' / 'session.json').exists())

        # Case 2: Other instance's live PID sits in a different bots_*_rule.pid (fallback scan) ->
        # must NOT kill it or remove its PID file.
        canon_pid.unlink()
        other_pid_file = self.dep_dir / 'bots_other_instance_rule.pid'
        other_pid_file.write_text(f'{other_child.pid}\n')
        proc_fallback = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'BCS_RULE_BOT_BIN="{fake_bin}"\n'
            'BCS_PORT=21000\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_clean',
        )
        self.assertEqual(proc_fallback.returncode, 0, proc_fallback.stdout + proc_fallback.stderr)
        self.assertIsNone(other_child.poll(), 'Fallback scan must not stop another instance rule host')
        self.assertTrue(other_pid_file.exists())

    def test_readonly_bcs_db_dir_preflight_fails_before_deleting_bots_local_state(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_keep","token":"tok"}')
        workspace.mkdir(parents=True)
        (workspace / 'MEMORY.md').write_text('keep-memory')
        db = self.bcs_data / 'bcs.db'
        db.write_text('readonly-db')

        # 1) Root-independent check: failing mktemp simulates a read-only filesystem
        # during the preflight probe (runs under both root and non-root).
        fake_mktemp_bin = self.root / 'fake_mktemp_bin'
        fake_mktemp_bin.mkdir(parents=True, exist_ok=True)
        mktemp_stub = fake_mktemp_bin / 'mktemp'
        mktemp_stub.write_text('#!/usr/bin/env bash\nexit 1\n')
        mktemp_stub.chmod(0o755)
        rofs_env = {'PATH': f'{fake_mktemp_bin}:{os.environ.get("PATH", "")}'}

        modes = [('rofs-mktemp', rofs_env, False)]
        # 2) On non-root hosts, also verify real chmod 0555 directory permissions.
        if os.geteuid() != 0:
            modes.append(('chmod-0555', None, True))

        for mode_label, extra_env, use_chmod in modes:
            if use_chmod:
                self.bcs_data.chmod(0o555)
            try:
                for cmd in ('bcs_bots_clean', 'all_clean'):
                    with self.subTest(mode=mode_label, cmd=cmd):
                        proc = self.run_bash(
                            f'BCS_DATA_DIR="{self.bcs_data}"\n'
                            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
                            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
                            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
                            'OPENCLAW_PROFILE_PREFIX=""\n'
                            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
                            'bcs_stop() { return 0; }\n'
                            'port_is_listening() { return 1; }\n'
                            'bcsfuse_clean() { return 0; }\n'
                            'frontend_clean() { return 0; }\n'
                            'gateway_clean() { return 0; }\n'
                            'demo_bot_clean() { return 0; }\n'
                            'backend_clean() { return 0; }\n'
                            'baas_clean() { return 0; }\n'
                            f'{cmd}',
                            extra_env=extra_env,
                            check=False,
                        )
                        self.assertNotEqual(proc.returncode, 0)
                        self.assertTrue(session.exists(), f'{cmd} ({mode_label}) must preserve bot session')
                        self.assertTrue((workspace / 'MEMORY.md').exists())
                        self.assertTrue(db.exists())
            finally:
                if use_chmod:
                    self.bcs_data.chmod(0o755)

    def test_lsof_rc1_with_stderr_or_silent_kernel_mismatch_fails_closed(self):
        import socket
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_r9_01","token":"tok"}')

        # 1) lsof exits 1 with stderr error text -> must fail closed (rc=2) and keep session.
        fake_bin_err = self.root / 'fake_lsof_stderr'
        fake_bin_err.mkdir()
        (fake_bin_err / 'lsof').write_text('#!/usr/bin/env bash\necho "lsof: Too many open files" >&2\nexit 1\n')
        (fake_bin_err / 'lsof').chmod(0o755)
        proc_err = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_reset',
            extra_env={'PATH': f'{fake_bin_err}:{os.environ.get("PATH", "")}'},
            check=False,
        )
        self.assertNotEqual(proc_err.returncode, 0)
        self.assertTrue(session.exists())

        # 2) Real listener active, lsof exits 1 with empty stdout/stderr -> kernel cross-check
        # must detect the mismatch and fail closed (rc=2) while preserving session.
        if Path('/proc/net/tcp').is_file():
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind(('127.0.0.1', 0))
                srv.listen(1)
                busy_port = srv.getsockname()[1]

                fake_bin_silent = self.root / 'fake_lsof_silent'
                fake_bin_silent.mkdir()
                (fake_bin_silent / 'lsof').write_text('#!/usr/bin/env bash\nexit 1\n')
                (fake_bin_silent / 'lsof').chmod(0o755)
                proc_silent = self.run_bash(
                    f'port_listening_pids {busy_port}',
                    extra_env={'PATH': f'{fake_bin_silent}:{os.environ.get("PATH", "")}'},
                    check=False,
                )
                self.assertEqual(proc_silent.returncode, 2, proc_silent.stdout + proc_silent.stderr)

            # Counterexample: genuinely free port + lsof rc=1 with empty stderr -> confirmed free (rc=1).
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tmp_sock:
                tmp_sock.bind(('127.0.0.1', 0))
                free_port = tmp_sock.getsockname()[1]
            proc_free = self.run_bash(
                f'port_listening_pids {free_port}',
                extra_env={'PATH': f'{fake_bin_silent}:{os.environ.get("PATH", "")}'},
                check=False,
            )
            self.assertEqual(proc_free.returncode, 1, proc_free.stdout + proc_free.stderr)

    def test_bcs_persisted_port_preserves_other_instance_and_stops_own(self):
        import socket
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            persisted_port = sock.getsockname()[1]
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            current_port = sock.getsockname()[1]

        (self.bcs_config_dir / 'bcs-config.toml').write_text(f'port = {persisted_port}\n')
        other_cfg = self.root / 'other-bcs-config'
        other_cfg.mkdir()
        fake_bcs = self.root / 'bcs'
        fake_bcs.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n')
        fake_bcs.chmod(0o755)

        import shutil
        python_bin = shutil.which('python3')
        self.assertIsNotNone(python_bin)

        # 1) Same-repo BCS process with a different --config-dir must NOT be stopped.
        other_proc = subprocess.Popen(
            [str(fake_bcs), '-c', 'import time; time.sleep(60)', '--config-dir', str(other_cfg)],
            executable=python_bin,
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (other_proc.kill() if other_proc.poll() is None else None, other_proc.wait()))

        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-bcs-db')
        proc_other = self.run_bash(
            f'BCS_PORT={current_port}\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            f'port_listening_pids() {{ [ "$1" = "{persisted_port}" ] && {{ printf "%s\\n" "{other_proc.pid}"; return 0; }}; return 1; }}\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc_other.returncode, 0)
        self.assertIn('does not match this instance', proc_other.stdout + proc_other.stderr)
        self.assertIsNone(other_proc.poll(), 'Persisted port check must not stop another BCS instance')
        self.assertTrue(db.exists())
        other_proc.kill()
        other_proc.wait()

        # 2) Counterexample: our own BCS process with matching --config-dir IS stopped and DB cleaned.
        own_proc = subprocess.Popen(
            [str(fake_bcs), '-c', 'import time; time.sleep(60)', '--config-dir', str(self.bcs_config_dir)],
            executable=python_bin,
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (own_proc.kill() if own_proc.poll() is None else None, own_proc.wait()))

        proc_own = self.run_bash(
            f'BCS_PORT={current_port}\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            f'port_listening_pids() {{ if [ "$1" = "{persisted_port}" ] && kill -0 {own_proc.pid} 2>/dev/null && ! ps -p {own_proc.pid} -o stat= 2>/dev/null | grep -q "^Z"; then printf "%s\\n" "{own_proc.pid}"; return 0; fi; return 1; }}\n'
            'bcs_clean',
            check=False,
        )
        self.assertEqual(proc_own.returncode, 0, proc_own.stdout + proc_own.stderr)
        own_proc.wait(timeout=5)
        self.assertIsNotNone(own_proc.poll(), 'Own BCS instance on persisted port must be stopped')
        self.assertFalse(db.exists())

    def test_openclaw_argv_preserving_process_checks_state_dir(self):
        self.write_dynamic_manifest('openclaw')
        profile_dir = self.openclaw_root / 'profiles' / 'helper'
        other_state = self.root / 'other_state' / 'helper'
        profile_dir.mkdir(parents=True)
        other_state.mkdir(parents=True)
        (profile_dir / 'openclaw.json').write_text(json.dumps({
            'gateway': {'port': 31001},
            'agents': {'defaults': {'workspace': str(self.openclaw_root / 'workspaces' / 'helper' / 'workspace')}},
        }))

        fake_openclaw = self.root / 'openclaw'
        fake_openclaw.write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n')
        fake_openclaw.chmod(0o755)

        import shutil
        python_bin = shutil.which('python3')
        self.assertIsNotNone(python_bin)

        # 1) Same --profile helper argv, different OPENCLAW_STATE_DIR -> must NOT be stopped.
        other_env = os.environ.copy()
        other_env['OPENCLAW_STATE_DIR'] = str(other_state)
        other_proc = subprocess.Popen(
            [str(fake_openclaw), '-c', 'import time; time.sleep(60)', '--profile', 'helper', 'gateway', 'run'],
            executable=python_bin,
            cwd=self.root,
            env=other_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (other_proc.kill() if other_proc.poll() is None else None, other_proc.wait()))

        proc_refuse = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_stop_rule_host() { return 0; }\n'
            'bots_dynamic_config_matches() { return 0; }\n'
            f'port_listening_pids() {{ [ "$1" = "31001" ] && {{ printf "%s\\n" "{other_proc.pid}"; return 0; }}; return 1; }}\n'
            'bots_dynamic_stop',
            check=False,
        )
        self.assertNotEqual(proc_refuse.returncode, 0)
        self.assertIn('OPENCLAW_STATE_DIR does not match', proc_refuse.stdout + proc_refuse.stderr)
        self.assertIsNone(other_proc.poll(), 'Same-profile OpenClaw with different OPENCLAW_STATE_DIR must not be stopped')
        other_proc.kill()
        other_proc.wait()

        # 2) Counterexample: matching OPENCLAW_STATE_DIR -> stopped cleanly.
        own_env = os.environ.copy()
        own_env['OPENCLAW_STATE_DIR'] = str(profile_dir)
        own_proc = subprocess.Popen(
            [str(fake_openclaw), '-c', 'import time; time.sleep(60)', '--profile', 'helper', 'gateway', 'run'],
            executable=python_bin,
            cwd=self.root,
            env=own_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (own_proc.kill() if own_proc.poll() is None else None, own_proc.wait()))

        proc_own = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_stop_rule_host() { return 0; }\n'
            'bots_dynamic_config_matches() { return 0; }\n'
            f'port_listening_pids() {{ if [ "$1" = "31001" ] && kill -0 {own_proc.pid} 2>/dev/null; then printf "%s\\n" "{own_proc.pid}"; return 0; fi; return 1; }}\n'
            'bots_dynamic_stop',
            check=False,
        )
        self.assertEqual(proc_own.returncode, 0, proc_own.stdout + proc_own.stderr)
        self.assertIsNotNone(own_proc.poll(), 'Own OpenClaw process with matching OPENCLAW_STATE_DIR must be stopped')

    def test_bcs_clean_reads_custom_config_dir_and_fails_closed_on_unreadable_config(self):
        custom_cfg = self.root / 'custom-bcs-cfg'
        custom_cfg.mkdir()
        (custom_cfg / 'bcs-config.toml').write_text('port = 29123\n')
        db = self.bcs_data / 'bcs.db'
        db.write_text('keep-custom-cfg-db')

        # 1) Custom BCS_CONFIG_DIR persisted port is occupied -> must fail closed and keep DB.
        proc_custom = self.run_bash(
            'BCS_PORT=29000\n'
            f'BCS_CONFIG_DIR="{custom_cfg}"\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_listening_pids() { [ "$1" = "29123" ] && { echo 999999; return 0; }; return 1; }\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc_custom.returncode, 0)
        self.assertTrue(db.exists())

        # 2) Symlinked (or unreadable) config file -> must fail closed and keep DB.
        bad_cfg = self.root / 'bad-bcs-cfg'
        bad_cfg.mkdir()
        target_cfg = self.root / 'real-config.toml'
        target_cfg.write_text('port = 29124\n')
        (bad_cfg / 'bcs-config.toml').symlink_to(target_cfg)
        proc_bad = self.run_bash(
            'BCS_PORT=29000\n'
            f'BCS_CONFIG_DIR="{bad_cfg}"\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_listening_pids() { return 1; }\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc_bad.returncode, 0)
        self.assertTrue(db.exists())

    def test_rule_host_switched_target_dir_and_shared_profile_root_block_reset(self):
        self.write_dynamic_manifest('rule')
        profile_root = self.openclaw_root / 'profiles'
        profile = profile_root / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"rule_keep","token":"tok"}')

        old_target = self.root / 'target-old' / 'debug'
        new_target = self.root / 'target-new' / 'debug'
        old_target.mkdir(parents=True)
        new_target.mkdir(parents=True)
        old_bin = old_target / 'bcs-rule-bot'
        new_bin = new_target / 'bcs-rule-bot'
        for b in (old_bin, new_bin):
            b.write_text('#!/usr/bin/env bash\nsleep 60\n')
            b.chmod(0o755)

        # 1) Rule host started from old CARGO_TARGET_DIR sharing same --profile-root -> must block reset.
        old_proc = subprocess.Popen(
            [str(old_bin), 'run', '--manifest', str(self.profile_dir / 'bots.json'),
             '--bcs-url', 'ws://127.0.0.1:21000/ws/bot', '--profile-root', str(profile_root)],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (old_proc.kill() if old_proc.poll() is None else None, old_proc.wait()))
        hist_pid = self.dep_dir / 'bots_hist_target_rule.pid'
        hist_pid.write_text(f'{old_proc.pid}\n')

        proc_target = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'CARGO_TARGET_DIR="{self.root / "target-new"}"\n'
            'BCS_PORT=21000\n'
            f'OPENCLAW_PROFILE_ROOT="{profile_root}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertNotEqual(proc_target.returncode, 0)
        self.assertIsNone(old_proc.poll())
        self.assertTrue(session.exists())
        old_proc.kill()
        old_proc.wait()
        hist_pid.unlink()

        # 2) Another manifest sharing same --profile-root -> must block reset.
        other_manifest_dir = self.root / 'other_manifest'
        other_manifest_dir.mkdir()
        other_manifest = other_manifest_dir / 'bots.json'
        other_manifest.write_text((self.profile_dir / 'bots.json').read_text())
        shared_proc = subprocess.Popen(
            [str(new_bin), 'run', '--manifest', str(other_manifest),
             '--bcs-url', 'ws://127.0.0.1:21000/ws/bot', '--profile-root', str(profile_root)],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (shared_proc.kill() if shared_proc.poll() is None else None, shared_proc.wait()))
        hist_pid.write_text(f'{shared_proc.pid}\n')

        proc_shared = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'CARGO_TARGET_DIR="{self.root / "target-new"}"\n'
            'BCS_PORT=21000\n'
            f'OPENCLAW_PROFILE_ROOT="{profile_root}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertNotEqual(proc_shared.returncode, 0)
        self.assertIsNone(shared_proc.poll())
        self.assertTrue(session.exists())
        shared_proc.kill()
        shared_proc.wait()
        hist_pid.unlink()

        # 3) Counterexample: live rule host with an independent --profile-root -> reset succeeds.
        indep_root = self.root / 'independent_profiles'
        indep_root.mkdir()
        indep_proc = subprocess.Popen(
            [str(new_bin), 'run', '--manifest', str(other_manifest),
             '--bcs-url', 'ws://127.0.0.1:21000/ws/bot', '--profile-root', str(indep_root)],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (indep_proc.kill() if indep_proc.poll() is None else None, indep_proc.wait()))
        hist_pid.write_text(f'{indep_proc.pid}\n')

        proc_indep = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'CARGO_TARGET_DIR="{self.root / "target-new"}"\n'
            'BCS_PORT=21000\n'
            f'OPENCLAW_PROFILE_ROOT="{profile_root}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertEqual(proc_indep.returncode, 0, proc_indep.stdout + proc_indep.stderr)
        self.assertIsNone(indep_proc.poll(), 'Independent rule host must remain running')
        self.assertFalse(session.exists())

    def test_bots_reset_preflight_blocks_partial_delete_on_unwritable_openclaw_dir(self):
        self.write_dynamic_manifest('openclaw')
        profile = self.openclaw_root / 'profiles' / 'helper'
        workspace = self.openclaw_root / 'workspaces' / 'helper' / 'workspace'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"bot_ro","token":"tok"}')
        workspace.mkdir(parents=True)
        (workspace / 'MEMORY.md').write_text('keep-memory')
        claude_marker = self.root / 'claude_deleted'

        fake_mktemp_bin = self.root / 'fake_mktemp_bots'
        fake_mktemp_bin.mkdir(parents=True, exist_ok=True)
        (fake_mktemp_bin / 'mktemp').write_text('#!/usr/bin/env bash\nexit 1\n')
        (fake_mktemp_bin / 'mktemp').chmod(0o755)

        proc = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'hybrid_clean_attached_claude_runtime_preflight() { return 0; }\n'
            f'hybrid_clean_attached_claude_runtime() {{ touch "{claude_marker}"; return 0; }}\n'
            'bots_dynamic_stop() { return 0; }\n'
            'port_is_listening() { return 1; }\n'
            'bots_reset_local_state',
            extra_env={'PATH': f'{fake_mktemp_bin}:{os.environ.get("PATH", "")}'},
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(claude_marker.exists(), 'Claude runtime must not be deleted when OpenClaw dir preflight fails')
        self.assertTrue(session.exists())
        self.assertTrue((workspace / 'MEMORY.md').exists())

    def test_retitled_gateway_trailing_space_and_recorded_instance_metadata_on_both_entrypoints(self):
        import shutil
        node_bin = shutil.which('node')
        if not node_bin:
            self.skipTest('node not available')

        self.write_dynamic_manifest('openclaw')
        profile_dir = self.openclaw_root / 'profiles' / 'helper'
        other_state = self.root / 'other_state' / 'helper'
        profile_dir.mkdir(parents=True)
        other_state.mkdir(parents=True)

        # Spawn a real retitled node child WITHOUT OPENCLAW_STATE_DIR in env
        # (simulates macOS where `ps eww` omits env vars for retitled Node),
        # and stub process_command to return "openclaw-gateway  " (trailing spaces).
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith('OPENCLAW_')}
        own_proc = subprocess.Popen(
            [node_bin, '-e', 'process.title = "openclaw-gateway"; setInterval(() => {}, 60000);'],
            cwd=self.root,
            env=clean_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (own_proc.kill() if own_proc.poll() is None else None, own_proc.wait()))

        other_proc = subprocess.Popen(
            [node_bin, '-e', 'process.title = "openclaw-gateway"; setInterval(() => {}, 60000);'],
            cwd=self.root,
            env=clean_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (other_proc.kill() if other_proc.poll() is None else None, other_proc.wait()))

        # Record gateway instance metadata ONLY for own_proc under profile_dir.
        rec = self.run_bash(
            f'source "{REPO / "apps/bcs/scripts/bcs_bots/openclaw_process.sh"}"\n'
            f'openclaw_record_gateway_instance "{profile_dir}" "{own_proc.pid}" ""\n'
        )
        self.assertEqual(rec.returncode, 0, rec.stdout + rec.stderr)

        # 1) Dynamic entrypoint: other_proc (unrecorded, no env) MUST NOT be stopped and returns non-zero.
        proc_other = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_stop_rule_host() { return 0; }\n'
            'bots_dynamic_config_matches() { return 0; }\n'
            'process_command() { printf "openclaw-gateway   \\n"; }\n'
            f'port_listening_pids() {{ [ "$1" = "31001" ] && {{ printf "%s\\n" "{other_proc.pid}"; return 0; }}; return 1; }}\n'
            'bots_dynamic_stop',
            check=False,
        )
        self.assertNotEqual(proc_other.returncode, 0)
        self.assertIsNone(other_proc.poll(), 'Unrecorded retitled gateway must NOT be stopped')

        # 2) Dynamic entrypoint: own_proc (matching recorded PID + lstart + state dir, trailing spaces in ps) IS stopped.
        proc_own = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            f'OPENCLAW_WORKSPACE_ROOT="{self.openclaw_root / "workspaces"}"\n'
            'bots_dynamic_stop_rule_host() { return 0; }\n'
            'bots_dynamic_config_matches() { return 0; }\n'
            'process_command() { printf "openclaw-gateway   \\n"; }\n'
            f'port_listening_pids() {{ if [ "$1" = "31001" ] && kill -0 {own_proc.pid} 2>/dev/null && ! ps -p {own_proc.pid} -o stat= 2>/dev/null | grep -q "^Z"; then printf "%s\\n" "{own_proc.pid}"; return 0; fi; return 1; }}\n'
            'bots_dynamic_stop',
            check=False,
        )
        self.assertEqual(proc_own.returncode, 0, proc_own.stdout + proc_own.stderr)
        own_proc.wait(timeout=5)
        self.assertIsNotNone(own_proc.poll(), 'Recorded retitled gateway with trailing spaces must be stopped')

        # 3) Default 5-bot entrypoint (start_bcs_bots.sh stop_port_if_owned):
        #    Must refuse unrecorded other_proc AND return non-zero (not swallow failure).
        proc_5bot_refuse = self.run_bash(
            f'source "{REPO / "apps/bcs/scripts/bcs_bots/openclaw_process.sh"}"\n'
            f'REPO_ROOT="{self.root}"\n'
            'warn() { echo "WARN: $*"; }\n'
            'info() { echo "INFO: $*"; }\n'
            'process_cwd() { printf "%s\\n" "$REPO_ROOT"; }\n'
            'process_command() { printf "openclaw-gateway   \\n"; }\n'
            f'port_pids() {{ [ "$1" = "30001" ] && {{ printf "%s\\n" "{other_proc.pid}"; return 0; }}; return 1; }}\n'
            'terminate_process() { kill "$1" 2>/dev/null || true; }\n'
            f'eval "$(awk \'/^stop_pid_if_owned\\(\\)/,/^source /\' "{REPO / "apps/bcs/scripts/start_bcs_bots.sh"}" | sed \'$d\')"\n'
            f'stop_port_if_owned 30001 "OpenClaw bot" "$(openclaw_cmd_pattern ceo)" "{profile_dir}"',
            check=False,
        )
        self.assertNotEqual(proc_5bot_refuse.returncode, 0)
        self.assertIsNone(other_proc.poll(), 'Default 5-bot stop must preserve non-matching retitled gateway and fail')

        # 4) Default 5-bot entrypoint: once recorded, stops own instance cleanly (rc=0).
        rec2 = self.run_bash(
            f'source "{REPO / "apps/bcs/scripts/bcs_bots/openclaw_process.sh"}"\n'
            f'openclaw_record_gateway_instance "{profile_dir}" "{other_proc.pid}" ""\n'
        )
        self.assertEqual(rec2.returncode, 0, rec2.stdout + rec2.stderr)
        proc_5bot_own = self.run_bash(
            f'source "{REPO / "apps/bcs/scripts/bcs_bots/openclaw_process.sh"}"\n'
            f'REPO_ROOT="{self.root}"\n'
            'warn() { echo "WARN: $*"; }\n'
            'info() { echo "INFO: $*"; }\n'
            'process_cwd() { printf "%s\\n" "$REPO_ROOT"; }\n'
            'process_command() { printf "openclaw-gateway   \\n"; }\n'
            f'port_pids() {{ [ "$1" = "30001" ] && {{ printf "%s\\n" "{other_proc.pid}"; return 0; }}; return 1; }}\n'
            'terminate_process() { kill "$1" 2>/dev/null || true; }\n'
            f'eval "$(awk \'/^stop_pid_if_owned\\(\\)/,/^source /\' "{REPO / "apps/bcs/scripts/start_bcs_bots.sh"}" | sed \'$d\')"\n'
            f'stop_port_if_owned 30001 "OpenClaw bot" "$(openclaw_cmd_pattern ceo)" "{profile_dir}"',
            check=False,
        )
        self.assertEqual(proc_5bot_own.returncode, 0, proc_5bot_own.stdout + proc_5bot_own.stderr)
        other_proc.wait(timeout=5)
        self.assertIsNotNone(other_proc.poll())

    def test_cross_terminal_bcs_clean_preserves_live_sqlite_db_and_rejects_portless_config(self):
        import sqlite3
        custom_cfg = self.root / 'custom-bcs-cfg-r10'
        custom_cfg.mkdir()
        (custom_cfg / 'bcs-config.toml').write_text('port = 29123\n')

        db_path = self.bcs_data / 'bcs.db'
        conn = sqlite3.connect(db_path)
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)')
        conn.execute("INSERT INTO items (val) VALUES ('row1'), ('row2')")
        conn.commit()
        self.addCleanup(conn.close)

        # Record BCS instance metadata (custom config dir + port 29123) into default BCS_DATA_DIR.
        live_proc = subprocess.Popen(
            ['sleep', '60'],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (live_proc.kill() if live_proc.poll() is None else None, live_proc.wait()))

        rec = self.run_bash(
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'bcs_record_instance_meta "{live_proc.pid}" 29123 "{custom_cfg}" "{self.bcs_data}"\n'
        )
        self.assertEqual(rec.returncode, 0, rec.stdout + rec.stderr)

        # 1) Fresh terminal WITHOUT BCS_CONFIG_DIR and WITHOUT BCS_PORT=29123:
        #    Must detect recorded port 29123 / live instance / open SQLite connection,
        #    fail closed, and preserve all 3 SQLite files with committed rows intact.
        proc_clean = self.run_bash(
            'BCS_PORT=21000\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            f'port_listening_pids() {{ [ "$1" = "29123" ] && {{ printf "%s\\n" "{live_proc.pid}"; return 0; }}; return 1; }}\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc_clean.returncode, 0)
        self.assertTrue(db_path.exists())
        conn.close()
        with sqlite3.connect(db_path) as check_conn:
            rows = [r[0] for r in check_conn.execute('SELECT val FROM items ORDER BY id').fetchall()]
        self.assertEqual(rows, ['row1', 'row2'], 'Committed SQLite rows must survive failed cross-terminal clean')

        # 2) Generated config missing top-level `port =` -> fail closed and keep DB.
        live_proc.kill()
        live_proc.wait()
        (self.bcs_data / '.bcs-instance.meta').unlink(missing_ok=True)
        (self.bcs_config_dir / 'bcs-config.toml').write_text('[database]\nport = 3306\n')
        proc_portless = self.run_bash(
            'BCS_PORT=21000\n'
            f'BCS_DATA_DIR="{self.bcs_data}"\n'
            f'BCS_RUNTIME_CONFIG_DIR="{self.bcs_config_dir}"\n'
            'bcs_stop() { return 0; }\n'
            'port_listening_pids() { return 1; }\n'
            'bcs_clean',
            check=False,
        )
        self.assertNotEqual(proc_portless.returncode, 0)
        self.assertIn('missing top-level port', proc_portless.stdout + proc_portless.stderr)
        self.assertTrue(db_path.exists())

    def test_custom_rule_binary_name_and_default_5bot_reset_check_active_rule_host(self):
        self.write_dynamic_manifest('rule')
        profile_root = self.openclaw_root / 'profiles'
        profile = profile_root / 'helper'
        (profile / '.bcs').mkdir(parents=True)
        session = profile / '.bcs' / 'session.json'
        session.write_text('{"bot_uuid":"rule_custom","token":"tok"}')

        custom_bin = self.root / 'my-custom-rule-host'
        custom_bin.write_text('#!/usr/bin/env bash\nsleep 60\n')
        custom_bin.chmod(0o755)

        rule_proc = subprocess.Popen(
            [str(custom_bin), 'run', '--manifest', str(self.profile_dir / 'bots.json'),
             '--bcs-url', 'ws://127.0.0.1:21000/ws/bot', '--profile-root', str(profile_root)],
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (rule_proc.kill() if rule_proc.poll() is None else None, rule_proc.wait()))
        hist_pid = self.dep_dir / 'bots_legacy_spelling_rule.pid'
        hist_pid.write_text(f'{rule_proc.pid}\n')

        # 1) F1: Custom binary name + historical PID spelling under different path spellings -> blocks dynamic reset.
        for spelling in (str(self.profile_dir), f'{self.profile_dir}/', f'./{self.profile_dir.relative_to(self.root)}'):
            with self.subTest(spelling=spelling):
                proc_f1 = self.run_bash(
                    f'cd "{self.root}"\n'
                    f'BOTS_PROFILE_DIR="{spelling}"\n'
                    'BCS_PORT=21000\n'
                    f'OPENCLAW_PROFILE_ROOT="{profile_root}"\n'
                    'OPENCLAW_PROFILE_PREFIX=""\n'
                    'bots_dynamic_reset',
                    check=False,
                )
                self.assertNotEqual(proc_f1.returncode, 0)
                self.assertIsNone(rule_proc.poll())
                self.assertTrue(session.exists())

        # 2) F2: Default 5-bot reset sharing OPENCLAW_PROFILE_ROOT while rule host is alive -> blocks reset.
        proc_f2 = self.run_bash(
            'BOTS_PROFILE_DIR=""\n'
            'BCS_PORT=21000\n'
            f'OPENCLAW_PROFILE_ROOT="{profile_root}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_run_stack_script() { echo "UNEXPECTED_STACK_RESET"; return 0; }\n'
            'bots_reset_local_state',
            check=False,
        )
        self.assertNotEqual(proc_f2.returncode, 0)
        self.assertNotIn('UNEXPECTED_STACK_RESET', proc_f2.stdout + proc_f2.stderr)
        self.assertIsNone(rule_proc.poll())
        self.assertTrue(session.exists())

        # 3) Counterexample: unrelated reused PID (sleep) does NOT deadlock reset.
        rule_proc.kill()
        rule_proc.wait()
        unrelated = subprocess.Popen(['sleep', '60'], cwd=self.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (unrelated.kill() if unrelated.poll() is None else None, unrelated.wait()))
        hist_pid.write_text(f'{unrelated.pid}\n')

        proc_reused = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            'BCS_PORT=21000\n'
            f'OPENCLAW_PROFILE_ROOT="{profile_root}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'bots_dynamic_reset',
            check=False,
        )
        self.assertEqual(proc_reused.returncode, 0, proc_reused.stdout + proc_reused.stderr)
        self.assertIsNone(unrelated.poll(), 'Unrelated reused PID must remain alive')
        self.assertFalse(session.exists())

    def test_claude_bots_preflight_blocks_delete_when_workspace_unwritable_and_status_reports_unknown_on_rc2(self):
        # 1) F5: Claude workspace unwritable -> claude_bots_clean fails before deleting config or state.
        claude_cfg = self.dep_dir / 'claude-cfg'
        claude_ws = self.dep_dir / 'claude-ws'
        claude_cfg.mkdir(parents=True)
        claude_ws.mkdir(parents=True)
        (claude_cfg / 'settings.json').write_text('{}')
        (claude_ws / 'README.md').write_text('keep')
        state_file = self.dep_dir / 'claude_bots_state.json'
        state_file.write_text(json.dumps({'claude_config_dir': str(claude_cfg), 'workspace': str(claude_ws)}))

        fake_mktemp = self.root / 'fake_mktemp_claude'
        fake_mktemp.mkdir()
        (fake_mktemp / 'mktemp').write_text('#!/usr/bin/env bash\nexit 1\n')
        (fake_mktemp / 'mktemp').chmod(0o755)

        proc_claude = self.run_bash(
            f'source "{REPO / "singlebox/modules/claude_bots.sh"}"\n'
            f'CLAUDE_BOTS_STATE_FILE="{state_file}"\n'
            'claude_bots_clean',
            extra_env={'PATH': f'{fake_mktemp}:{os.environ.get("PATH", "")}'},
            check=False,
        )
        self.assertNotEqual(proc_claude.returncode, 0)
        self.assertTrue((claude_cfg / 'settings.json').exists())
        self.assertTrue((claude_ws / 'README.md').exists())
        self.assertTrue(state_file.exists())

        # 2) F7: lsof rc=2 -> bots_dynamic_status and bots_status print Unknown (not Stopped) and return non-zero.
        self.write_dynamic_manifest('openclaw')
        proc_dyn_status = self.run_bash(
            f'BOTS_PROFILE_DIR="{self.profile_dir}"\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'port_is_listening() { return 2; }\n'
            'bots_dynamic_status',
            check=False,
        )
        self.assertNotEqual(proc_dyn_status.returncode, 0)
        self.assertIn('Unknown', proc_dyn_status.stdout)
        self.assertNotIn('Stopped', proc_dyn_status.stdout)

        proc_5bot_status = self.run_bash(
            'BOTS_PROFILE_DIR=""\n'
            f'OPENCLAW_PROFILE_ROOT="{self.openclaw_root / "profiles"}"\n'
            'OPENCLAW_PROFILE_PREFIX=""\n'
            'port_is_listening() { return 2; }\n'
            'bots_status',
            check=False,
        )
        self.assertNotEqual(proc_5bot_status.returncode, 0)
        self.assertIn('Unknown', proc_5bot_status.stdout)
        self.assertNotIn('Stopped', proc_5bot_status.stdout)


if __name__ == '__main__':
    unittest.main()
