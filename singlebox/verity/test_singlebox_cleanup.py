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
            'singlebox/env/*.sh',
            'singlebox/modules/*.sh',
            'singlebox/lib/*.sh',
            'apps/bcs/scripts/local_principal_env.sh',
        ):
            for source in REPO.glob(pattern):
                target = self.root / source.relative_to(REPO)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)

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
            (self.bcs_config_dir / fname).write_text(fname)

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
        cfg.write_text('generated')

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

        cfg.write_text('generated-again')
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
        cfg.write_text('keep')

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
        cfg.write_text('keep')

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
                    [str(fake_bin), 'run', '--manifest', str(manifest_path)],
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
            [str(fake_bin), 'run', '--manifest', str(manifest_path)],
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
        cfg.write_text('cfg')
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
        cfg.write_text('bcs-cfg')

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
        self.assertEqual(cfg.read_text(), 'bcs-cfg')
        self.assertEqual(session.read_text(), '{"bot_uuid":"bot_keep","token":"tok"}')
        self.assertTrue((workspace / 'AGENTS.md').exists())


if __name__ == '__main__':
    unittest.main()
