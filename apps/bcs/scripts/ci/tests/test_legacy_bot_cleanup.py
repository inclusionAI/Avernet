"""Exercise the legacy five-bot launcher without a real HOME, process lookup or network."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[2]
BOTS = {
    "ceo": "CEO",
    "product-manager": "产品经理",
    "engineering": "研发",
    "verification": "验证",
    "customer-service": "客服",
}


class LegacyBotCleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        app = self.root / "apps/bcs"
        scripts = app / "scripts"
        shutil.copytree(SCRIPTS / "bcs_bots", scripts / "bcs_bots")
        for name in ("start_bcs_bots.sh", "local_principal_env.sh", "bots_trusted_seed.sh"):
            shutil.copyfile(SCRIPTS / name, scripts / name)
        self.launcher = scripts / "start_bcs_bots.sh"

        # Allowlist utilities: no fallback to the host's lsof, pkill, curl or build tools.
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        for name in "bash cat chmod cp dirname grep head jq ln mkdir mktemp sed seq tr".split():
            binary = shutil.which(name)
            self.assertIsNotNone(binary, name)
            (bin_dir / name).symlink_to(binary)
        real_rm = shutil.which("rm")
        self.assertIsNotNone(real_rm, "rm")
        self.stub(bin_dir / "rm", f'''
if [ -n "${{FAIL_RM_MATCH:-}}" ]; then
    case "$*" in
        *"$FAIL_RM_MATCH"*) exit 1 ;;
    esac
fi
exec "{real_rm}" "$@"''')
        for name in ("openclaw", "sleep", "pkill", "nohup"):
            self.stub(bin_dir / name, "exit 0")
        self.stub(bin_dir / "lsof", 'echo probe >> "$HOME/probes"; exit 1')
        self.stub(bin_dir / "curl", '''
case "$*" in
    *DELETE*)
        echo "unexpected DELETE: $*" >> "$HOME/requests"
        exit 1
        ;;
    */health) exit 0 ;;
    */register/token*)
        if [ "${MOCK_REGISTER_401:-0}" = "1" ]; then
            printf '{"error":"unauthorized"}\\n401'
            exit 0
        fi
        ;;
esac
echo "unexpected: $*" >> "$HOME/requests"
exit 1''')
        for name in ("bcs", "bcs-admin"):
            self.stub(app / "target/debug" / name, "exit 0")
        self.stub(app / "target/debug/bcs-cli", '''
case "$1" in
    onboard) [ "${REJECT_TOKEN:-0}" = 0 ] || { echo "401 Unauthorized"; exit 1; } ;;
    visibility) ;;
    *) echo unexpected >> "$HOME/requests"; exit 1 ;;
esac''')
        plugin = app / "crates/plugins/openclaw-channel-bcn"
        (plugin / "dist/esm").mkdir(parents=True)
        (plugin / "node_modules").mkdir()
        (plugin / "dist/esm/index.js").touch()
        (plugin / "openclaw.plugin.json").touch()
        skill = app / "crates/tools/bcs-cli/bcs-coordination"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").touch()

        self.logs = self.root / "logs"
        self.env = {
            "PATH": str(bin_dir), "HOME": str(self.root), "TMPDIR": str(self.root),
            "OPENCLAW_LOG_ROOT": str(self.logs),
            "OPENCLAW_WORKSPACE_ROOT": str(self.root / "workspace"),
            "FIVE_BOTS_PROFILE_DIR": str(SCRIPTS.parents[2] / "singlebox/agents/5bots_profile"),
            "BCS_DATA_DIR": str(self.root / "data"), "BCS_BOTS_DETACHED": "1",
            "RUN_ONBOARD_AFTER_START": "0",
        }
        self.always_protected = {}
        self.bot_files = {}
        self.protect(self.always_protected, self.root / "data/bcs.db", "database")
        self.protect(self.always_protected, self.logs / "other.log", "not a launcher log")
        self.protect(self.always_protected, self.logs / "bcs_bot_ports.env", "BOT1_PORT=30001\n")
        self.seed_bot_files()

    def seed_bot_files(self, with_openclaw_json=False):
        self.bot_files = {}
        for profile, bot_name in BOTS.items():
            base = self.root / (".openclaw-" + profile)
            workspace = self.root / "workspace" / profile / "workspace"
            self.protect(self.bot_files, base / ".bcs/session.json", json.dumps({
                "bot_uuid": "saved-" + profile, "token": "dummy-session",
                "bcs_url": "ws://127.0.0.1:21000/ws/bot",
            }))
            self.protect(self.bot_files, base / "local.txt", profile)
            if with_openclaw_json:
                self.protect(self.bot_files, base / "openclaw.json", "{}")
            self.protect(self.bot_files, workspace / "MEMORY.md", "modified memory " + profile)
            self.protect(self.bot_files, workspace / "skills/bcs-coordination/local.txt", profile)
            log_file = self.logs / (bot_name + ".log")
            self.protect(self.bot_files, log_file, bot_name + " log")

    @staticmethod
    def stub(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    @staticmethod
    def protect(mapping, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        mapping[path] = content

    def launch(self, command, expected=0, check_bot_files=True, **env):
        result = subprocess.run(["bash", str(self.launcher), command], cwd=self.root,
                                env={**self.env, **env}, text=True, capture_output=True, timeout=15)
        output = result.stdout + result.stderr
        self.assertNotIn("dummy-session", output)
        self.assertFalse((self.root / "requests").exists(), command)
        self.assertEqual(result.returncode, expected, output)
        for path, content in self.always_protected.items():
            self.assertEqual(path.read_text(), content, str(path))
        if check_bot_files:
            for path, content in self.bot_files.items():
                self.assertEqual(path.read_text(), content, str(path))
        return output

    def test_stop_and_force_stop_preserve_profiles_sessions_workspaces_and_logs(self):
        for command in ("stop", "stop-bots", "force-stop", "force-stop-bots"):
            with self.subTest(command=command):
                self.seed_bot_files(with_openclaw_json=True)
                (self.logs / "bcs.log").write_text("bcs log")
                probes = self.root / "probes"
                probes.write_text("")
                self.launch(command)
                self.assertEqual(len(probes.read_text().splitlines()), 5 if command.endswith("-bots") else 6)
                self.assertEqual((self.logs / "bcs.log").read_text(), "bcs log")

    def test_clean_bots_preserves_identities_and_reset_removes_profiles(self):
        # Start first to generate valid openclaw.json, then run clean-bots + start-bots
        # twice to prove identities & workspaces survive without calling /register.
        self.launch("start", check_bot_files=False)
        (self.logs / "bcs.log").write_text("bcs log")
        probes = self.root / "probes"
        for _ in range(2):
            for bot_name in BOTS.values():
                (self.logs / (bot_name + ".log")).write_text(bot_name + " log")
            probes.write_text("")
            self.launch("clean-bots", check_bot_files=False)
            self.assertEqual(len(probes.read_text().splitlines()), 10)
            for profile, bot_name in BOTS.items():
                self.assertTrue((self.root / (".openclaw-" + profile) / ".bcs/session.json").is_file(), profile)
                self.assertTrue((self.root / "workspace" / profile / "workspace/MEMORY.md").is_file(), profile)
                self.assertFalse((self.logs / (bot_name + ".log")).exists(), bot_name)
            self.assertTrue((self.logs / "bcs.log").exists())

            self.launch("start-bots", check_bot_files=False)
            for profile in BOTS:
                config = json.loads((self.root / (".openclaw-" + profile) / "openclaw.json").read_text())
                self.assertEqual(config["channels"]["bcs"]["botId"], "saved-" + profile)

        # clean also preserves profiles, sessions, and workspaces (removes only logs)
        # so clean + start never registers duplicate identities against a preserved DB.
        for _ in range(2):
            for bot_name in BOTS.values():
                (self.logs / (bot_name + ".log")).write_text(bot_name + " log")
            (self.logs / "bcs.log").write_text("bcs log")
            probes.write_text("")
            self.launch("clean", check_bot_files=False)
            self.assertEqual(len(probes.read_text().splitlines()), 12)
            for profile, bot_name in BOTS.items():
                self.assertTrue((self.root / (".openclaw-" + profile) / ".bcs/session.json").is_file(), profile)
                self.assertTrue((self.root / "workspace" / profile / "workspace/MEMORY.md").is_file(), profile)
                self.assertFalse((self.logs / (bot_name + ".log")).exists(), bot_name)
            self.assertFalse((self.logs / "bcs.log").exists())

            self.launch("start", check_bot_files=False)
            for profile in BOTS:
                config = json.loads((self.root / (".openclaw-" + profile) / "openclaw.json").read_text())
                self.assertEqual(config["channels"]["bcs"]["botId"], "saved-" + profile)

        # reset-bots explicitly removes profiles, workspaces, and bot logs (preserving bcs.db & bcs.log).
        self.seed_bot_files(with_openclaw_json=True)
        (self.logs / "bcs.log").write_text("bcs log")
        probes.write_text("")
        self.launch("reset-bots", check_bot_files=False)
        self.assertEqual(len(probes.read_text().splitlines()), 10)
        for profile, bot_name in BOTS.items():
            self.assertFalse((self.root / (".openclaw-" + profile)).exists(), profile)
            self.assertFalse((self.root / "workspace" / profile / "workspace").exists(), profile)
            self.assertFalse((self.logs / (bot_name + ".log")).exists(), bot_name)
        self.assertTrue((self.logs / "bcs.log").exists())

    def test_clean_propagates_deletion_failures(self):
        cases = [
            ("clean-bots", "CEO.log"),
            ("reset-bots", ".openclaw-ceo"),
            ("reset-bots", "workspace/ceo/workspace"),
            ("reset-bots", "CEO.log"),
            ("clean", "bcs.log"),
        ]
        for command, fail_match in cases:
            with self.subTest(command=command, fail_match=fail_match):
                self.seed_bot_files(with_openclaw_json=True)
                (self.logs / "bcs.log").write_text("bcs log")
                self.launch(command, expected=1, check_bot_files=False, FAIL_RM_MATCH=fail_match)

    def test_clean_refuses_to_delete_when_port_remains_occupied(self):
        lsof_path = self.root / "bin/lsof"
        original_lsof = lsof_path.read_text()
        self.addCleanup(lambda: (lsof_path.write_text(original_lsof), lsof_path.chmod(0o700)))
        self.stub(lsof_path, '''
echo probe >> "$HOME/probes"
case "$*" in
    *:30001*) echo "999999"; exit 0 ;;
    *) exit 1 ;;
esac''')
        for command in ("clean-bots", "reset-bots", "clean"):
            with self.subTest(command=command):
                self.seed_bot_files(with_openclaw_json=True)
                (self.logs / "bcs.log").write_text("bcs log")
                output = self.launch(command, expected=1, check_bot_files=True)
                self.assertIn("still occupied", output)
                self.assertEqual((self.logs / "bcs.log").read_text(), "bcs log")

    def test_reset_refuses_symlinked_profile_or_parent_root(self):
        real_target = self.root / "real_target"
        real_target.mkdir()
        (real_target / "keep.txt").write_text("do not delete")
        self.seed_bot_files(with_openclaw_json=True)
        ceo_profile = self.root / ".openclaw-ceo"
        shutil.rmtree(ceo_profile)
        ceo_profile.symlink_to(real_target)
        output = self.launch("reset-bots", expected=1, check_bot_files=False)
        self.assertIn("unsafe bot profile directory", output)
        self.assertEqual((real_target / "keep.txt").read_text(), "do not delete")
        # Non-symlinked sibling bots must remain untouched because preflight runs before deletion.
        self.assertTrue((self.root / ".openclaw-product-manager/.bcs/session.json").is_file())

        # Symlinked workspace root must also be rejected before deleting anything.
        ceo_profile.unlink()
        self.seed_bot_files(with_openclaw_json=True)
        ws_link = self.root / "ws_root_link"
        ws_link.symlink_to(real_target)
        output = self.launch("reset-bots", expected=1, check_bot_files=False, OPENCLAW_WORKSPACE_ROOT=str(ws_link))
        self.assertIn("unsafe bot workspace root", output)
        self.assertEqual((real_target / "keep.txt").read_text(), "do not delete")

        # Symlinked STANDALONE_OPENCLAW_ROOT must be rejected even when profiles/ is a real subdir.
        standalone_real = self.root / "standalone_real"
        (standalone_real / "profiles").mkdir(parents=True)
        (standalone_real / "workspaces").mkdir(parents=True)
        (standalone_real / "profiles/keep.txt").write_text("standalone keep")
        standalone_link = self.root / "standalone_link"
        standalone_link.symlink_to(standalone_real)
        output = self.launch(
            "reset-bots",
            expected=1,
            check_bot_files=False,
            STANDALONE_OPENCLAW_ROOT=str(standalone_link),
            OPENCLAW_PROFILE_ROOT=str(standalone_link / "profiles"),
            OPENCLAW_WORKSPACE_ROOT=str(standalone_link / "workspaces"),
        )
        self.assertIn("unsafe STANDALONE_OPENCLAW_ROOT", output)
        self.assertEqual((standalone_real / "profiles/keep.txt").read_text(), "standalone keep")

        # Dot-dot path traversal segments must also be rejected.
        output = self.launch(
            "reset-bots",
            expected=1,
            check_bot_files=False,
            OPENCLAW_WORKSPACE_ROOT=str(self.root / "workspace/../workspace"),
        )
        self.assertIn("unsafe bot workspace root", output)

        # Symlinked parent above a real STANDALONE_OPENCLAW_ROOT must be allowed.
        real_parent = self.root / "real_parent"
        real_standalone = real_parent / "real_standalone_root"
        (real_standalone / "profiles" / "ceo" / ".bcs").mkdir(parents=True)
        (real_standalone / "profiles" / "ceo" / ".bcs" / "session.json").write_text('{"token":"t"}')
        (real_standalone / "workspaces" / "ceo").mkdir(parents=True)
        symlink_parent = self.root / "symlink_parent"
        symlink_parent.symlink_to(real_parent)
        via_link = symlink_parent / "real_standalone_root"
        output = self.launch(
            "reset-bots",
            expected=0,
            check_bot_files=False,
            STANDALONE_OPENCLAW_ROOT=str(via_link),
            OPENCLAW_PROFILE_ROOT=str(via_link / "profiles"),
            OPENCLAW_PROFILE_PREFIX="",
            OPENCLAW_WORKSPACE_ROOT=str(via_link / "workspaces"),
            OPENCLAW_WORKSPACE_LAYOUT="profile",
        )
        self.assertFalse((real_standalone / "profiles" / "ceo").exists())
        self.assertFalse((real_standalone / "workspaces" / "ceo").exists())

    def test_cleanup_fails_closed_without_lsof(self):
        # Remove the stubbed lsof from the allowlisted bin dir so command -v lsof fails.
        lsof_stub = self.root / "bin" / "lsof"
        if lsof_stub.exists():
            lsof_stub.unlink()
        for command in ("clean", "clean-bots", "reset-bots"):
            with self.subTest(command=command):
                self.seed_bot_files(with_openclaw_json=True)
                (self.logs / "bcs.log").write_text("bcs log")
                output = self.launch(command, expected=1, check_bot_files=True)
                self.assertIn("lsof", output)
                self.assertEqual((self.logs / "bcs.log").read_text(), "bcs log")

    def test_start_preserves_workspace_files_and_allows_missing_session(self):
        # Preserve existing workspace files across start even when session is present.
        self.launch("start", check_bot_files=False)
        for profile in BOTS:
            path = self.root / (".openclaw-" + profile) / "openclaw.json"
            config = json.loads(path.read_text())
            self.assertEqual(config["channels"]["bcs"]["botId"], "saved-" + profile)
            memory = self.root / "workspace" / profile / "workspace/MEMORY.md"
            self.assertEqual(memory.read_text(), "modified memory " + profile)
            skill = self.root / "workspace" / profile / "workspace/skills/bcs-coordination/SKILL.md"
            self.assertTrue(skill.is_file())
            self.assertEqual(
                (self.root / "workspace" / profile / "workspace/skills/bcs-coordination/local.txt").read_text(),
                profile,
            )

        # Missing session must not fail start or overwrite existing workspace files.
        for profile in BOTS:
            (self.root / (".openclaw-" + profile) / ".bcs/session.json").unlink()
        self.launch("start", check_bot_files=False, BCS_TRUSTED_SEED_BOTS="0")
        for profile in BOTS:
            memory = self.root / "workspace" / profile / "workspace/MEMORY.md"
            self.assertEqual(memory.read_text(), "modified memory " + profile)
            config = json.loads((self.root / (".openclaw-" + profile) / "openclaw.json").read_text())
            self.assertNotIn("botId", config["channels"]["bcs"])

        # Missing session with 401 from /register/token also starts cleanly and preserves MEMORY.md.
        self.launch("start-bots", check_bot_files=False, MOCK_REGISTER_401="1")
        for profile in BOTS:
            memory = self.root / "workspace" / profile / "workspace/MEMORY.md"
            self.assertEqual(memory.read_text(), "modified memory " + profile)

    def test_onboard_aliases_keep_sessions_even_on_rejection(self):
        self.assertIn("All bots onboarded!", self.launch("start-bots-onboard", check_bot_files=False))
        output = self.launch("start-bots+onboard", expected=1, check_bot_files=False, REJECT_TOKEN="1")
        self.assertIn("refusing to clear session", output)
        self.assertNotIn("purge bots", output)
        self.assertNotIn("clean bots", output)
        self.assertIn("start_bcs_bots.sh reset-bots", output)
        for profile in BOTS:
            session = self.root / (".openclaw-" + profile) / ".bcs/session.json"
            self.assertEqual(session.read_text(), self.bot_files[session])

    def test_malformed_session_blocks_start_and_does_not_hide_status(self):
        corrupt = self.root / ".openclaw-ceo/.bcs/session.json"
        self.protect(self.bot_files, corrupt, '{"token":"dummy-session"')
        output = self.launch("status")
        self.assertNotIn("lifecycle=resident", output)
        self.assertIn("bot_uuid unreadable", output)
        self.assertNotIn("purge bots", output)

        # Direct legacy launcher start must refuse to overwrite an existing corrupt session
        # and point to this launcher (not a potentially different singlebox instance).
        start_output = self.launch("start", expected=1, check_bot_files=True)
        self.assertIn("unusable session", start_output)
        self.assertIn("start_bcs_bots.sh reset-bots", start_output)
        self.assertNotIn("singlebox.sh clean bcs_bots", start_output)
        self.assertEqual(corrupt.read_text(), '{"token":"dummy-session"')

        # When invoked via singlebox, the hint points to singlebox.sh clean bcs_bots.
        sb_output = self.launch("start", expected=1, check_bot_files=True, SINGLEBOX_COMMAND="start")
        self.assertIn("singlebox.sh clean bcs_bots", sb_output)

    def test_status_and_help_without_installed_plugin(self):
        for command in ("status", "help", "--help", "-h"):
            with self.subTest(command=command):
                output = self.launch(command, BCN_PLUGIN_SOURCE="npm")
                self.assertNotIn("lifecycle=resident", output)
                self.assertNotIn("purge bots", output)
                if command == "status":
                    for profile in BOTS:
                        self.assertIn("saved-" + profile, output)
                else:
                    self.assertIn("force-stop-bots", output)
                    self.assertIn("clean-bots", output)
                    self.assertIn("reset-bots", output)
                    self.assertIn("preserves profiles, sessions, and workspaces", output)
                    self.assertIn("remove local bot profiles, workspaces", output)

    def test_cleanup_fails_closed_when_lsof_returns_probe_error_rc2(self):
        lsof_path = self.root / "bin/lsof"
        original_lsof = lsof_path.read_text()
        self.addCleanup(lambda: (lsof_path.write_text(original_lsof), lsof_path.chmod(0o700)))
        self.stub(lsof_path, 'echo probe >> "$HOME/probes"; exit 2')

        for command in ("clean", "clean-bots", "reset-bots"):
            with self.subTest(command=command):
                self.seed_bot_files(with_openclaw_json=True)
                (self.logs / "bcs.log").write_text("bcs log")
                output = self.launch(command, expected=1, check_bot_files=True)
                self.assertIn("lsof exit=2", output)
                self.assertEqual((self.logs / "bcs.log").read_text(), "bcs log")

    def test_reset_bots_refuses_delete_when_saved_gateway_port_is_listening_or_probe_fails(self):
        lsof_path = self.root / "bin/lsof"
        original_lsof = lsof_path.read_text()
        self.addCleanup(lambda: (lsof_path.write_text(original_lsof), lsof_path.chmod(0o700)))

        # Saved gateway.port in openclaw.json drifted to 30999 (not in BOT1-5 ports).
        saved_cfg = json.dumps({"gateway": {"port": 30999}})
        self.seed_bot_files(with_openclaw_json=False)
        ceo_cfg = self.root / ".openclaw-ceo/openclaw.json"
        self.protect(self.bot_files, ceo_cfg, saved_cfg)

        # 1) Saved gateway port 30999 is still listening -> must refuse reset-bots and keep all bot files.
        self.stub(lsof_path, '''
echo probe >> "$HOME/probes"
case "$*" in
    *:30999*) echo "999999"; exit 0 ;;
    *) exit 1 ;;
esac''')
        output_busy = self.launch("reset-bots", expected=1, check_bot_files=True)
        self.assertIn("30999", output_busy)
        self.assertIn("still occupied", output_busy)

        # 2) Probing saved gateway port 30999 fails with lsof rc=2 -> must fail closed and keep all bot files.
        self.stub(lsof_path, '''
echo probe >> "$HOME/probes"
case "$*" in
    *:30999*) exit 2 ;;
    *) exit 1 ;;
esac''')
        output_err = self.launch("reset-bots", expected=1, check_bot_files=True)
        self.assertIn("30999", output_err)

    def test_reset_bots_fails_closed_on_empty_corrupt_invalid_or_symlink_openclaw_json(self):
        for label, content in (
            ("zero-byte", ""),
            ("whitespace-only", "   \n\t "),
            ("corrupt-json", "{not-json"),
            ("non-object", "[]"),
            ("invalid-port", json.dumps({"gateway": {"port": 70000}})),
        ):
            with self.subTest(case=label):
                self.seed_bot_files(with_openclaw_json=True)
                ceo_cfg = self.root / ".openclaw-ceo/openclaw.json"
                self.protect(self.bot_files, ceo_cfg, content)
                output = self.launch("reset-bots", expected=1, check_bot_files=True)
                self.assertIn("openclaw.json", output)
                self.assertFalse((self.root / "probes").exists())

        # Symlinked openclaw.json must also fail closed before removing anything.
        self.seed_bot_files(with_openclaw_json=True)
        target_cfg = self.root / "external_openclaw.json"
        target_cfg.write_text("{}")
        ceo_cfg = self.root / ".openclaw-ceo/openclaw.json"
        ceo_cfg.unlink()
        ceo_cfg.symlink_to(target_cfg)
        self.bot_files.pop(ceo_cfg, None)
        output_link = self.launch("reset-bots", expected=1, check_bot_files=True)
        self.assertIn("non-regular OpenClaw config", output_link)
        self.assertTrue(ceo_cfg.is_symlink())
        self.assertEqual(target_cfg.read_text(), "{}")

    def test_assign_bot_ports_under_set_u_handles_probe_error_and_65535_cap(self):
        lsof_path = self.root / "bin/lsof"
        original_lsof = lsof_path.read_text()
        self.addCleanup(lambda: (lsof_path.write_text(original_lsof), lsof_path.chmod(0o700)))

        # The first probes are prerequisites. Only assignment loads this file.
        preferred = self.root / "preferred.env"
        preferred.write_text("BOT1_PORT=65535\n")
        for response, message in (("exit 2", "probe failed"), ("echo 999999", "exceeded 65535")):
            with self.subTest(message=message):
                self.stub(lsof_path, f'case "$*" in *:65535*) {response} ;; *) exit 1 ;; esac')
                output = self.launch(
                    "start", expected=1, BCS_BOT_PORT_AUTO="1", BCS_BOT_PORTS_FILE=str(preferred),
                )
                self.assertIn(message, output)
                self.assertEqual(preferred.read_text(), "BOT1_PORT=65535\n")

    def test_reset_stops_retitled_gateway_on_another_bots_current_port(self):
        profile = self.root / ".openclaw-ceo"
        (profile / "openclaw.json").write_text('{"gateway":{"port":30011}}')
        # Only listener discovery and cwd are synthetic. Use a real Node
        # process to exercise process.title, ps, environment lookup and stop.
        for tool in ("ps", "uname", "awk"):
            (self.root / "bin" / tool).symlink_to(shutil.which(tool))
        with subprocess.Popen(
            [shutil.which("node"), "-e", 'process.title="openclaw-gateway";console.log("ready");setTimeout(()=>{},30000)',
             "--", "--profile", "ceo", "gateway", "run"],
            cwd=self.root, env={"OPENCLAW_STATE_DIR": str(profile), "OPENCLAW_CONFIG_PATH": str(profile / "openclaw.json")},
            stdout=subprocess.PIPE, text=True,
        ) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), "ready")
                self.stub(self.root / "bin/lsof", f"""
case "$*" in
    *"-d cwd"*) echo "n$HOME" ;;
    *:30011*) ps -p {child.pid} -o command= | grep -q openclaw-gateway || exit 1; echo {child.pid} ;;
    *) exit 1 ;;
esac""")
                self.launch("reset-bots", check_bot_files=False)
                self.assertIsNotNone(child.poll())
                self.assertFalse(profile.exists())
            finally:
                child.kill()

    def test_reset_bots_preflights_all_workspaces_before_deleting_any(self):
        self.seed_bot_files(with_openclaw_json=True)
        # Simulate unwritable 5th bot workspace (customer-service) via mktemp failure.
        mktemp_path = self.root / "bin/mktemp"
        real_mktemp = str(mktemp_path.resolve())
        mktemp_path.unlink()
        self.addCleanup(lambda: (mktemp_path.unlink(missing_ok=True), mktemp_path.symlink_to(real_mktemp)))
        self.stub(mktemp_path, f'''
case "$*" in
    */workspace/customer-service/workspace*)
        exit 1
        ;;
esac
exec "{real_mktemp}" "$@"''')
        output = self.launch("reset-bots", expected=1, check_bot_files=False)
        self.assertIn("workspace directory", output)
        # All 5 bots' profiles and workspaces must remain untouched.
        for profile in ("ceo", "product-manager", "engineering", "verification", "customer-service"):
            self.assertTrue((self.root / (".openclaw-" + profile) / ".bcs/session.json").is_file(), profile)
            self.assertTrue((self.root / "workspace" / profile / "workspace/MEMORY.md").is_file(), profile)


if __name__ == "__main__":
    unittest.main()
