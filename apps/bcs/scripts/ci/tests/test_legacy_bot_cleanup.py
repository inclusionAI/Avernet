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
PURGE = "singlebox.sh purge bots --bot-profile NAME --allow-resident"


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
        for name in "bash cat chmod cp dirname grep head jq ln mkdir mktemp rm sed seq tr".split():
            binary = shutil.which(name)
            self.assertIsNotNone(binary, name)
            (bin_dir / name).symlink_to(binary)
        for name in ("openclaw", "sleep", "pkill", "nohup"):
            self.stub(bin_dir / name, "exit 0")
        self.stub(bin_dir / "lsof", 'echo probe >> "$HOME/probes"; exit 1')
        self.stub(bin_dir / "curl", '''
case "$*" in
    *DELETE*) ;;
    */health) exit 0 ;;
esac
echo unexpected >> "$HOME/requests"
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
            "BCS_BOTS_PRESERVE_FILES": "0", "RUN_ONBOARD_AFTER_START": "0",
        }
        self.protected = {}
        self.protect(self.root / "data/bcs.db", "database")
        self.protect(self.logs / "other.log", "not a launcher log")
        self.protect(self.logs / "bcs_bot_ports.env", "BOT1_PORT=30001\n")
        for profile in BOTS:
            base = self.root / (".openclaw-" + profile)
            workspace = self.root / "workspace" / profile / "workspace"
            self.protect(base / ".bcs/session.json", json.dumps({
                "bot_uuid": "saved-" + profile, "token": "dummy-session",
                "bcs_url": "ws://127.0.0.1:21000/ws/bot",
            }))
            self.protect(base / "local.txt", profile)
            self.protect(workspace / "MEMORY.md", "resident memory " + profile)
            self.protect(workspace / "skills/bcs-coordination/local.txt", profile)

    @staticmethod
    def stub(path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    def protect(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        self.protected[path] = content

    def launch(self, command, expected=0, **env):
        result = subprocess.run(["bash", str(self.launcher), command], cwd=self.root,
                                env={**self.env, **env}, text=True, capture_output=True, timeout=15)
        output = result.stdout + result.stderr
        self.assertNotIn("dummy-session", output)
        self.assertFalse((self.root / "requests").exists(), command)
        self.assertEqual(result.returncode, expected, output)
        for path, content in self.protected.items():
            self.assertEqual(path.read_text(), content, str(path))
        return output

    def test_stop_and_clean_aliases(self):
        for profile in BOTS:
            self.protect(self.root / (".openclaw-" + profile) / "openclaw.json", profile)
        for command in ("stop", "stop-bots", "force-stop", "force-stop-bots", "clean", "clean-bots"):
            with self.subTest(command=command):
                probes = self.root / "probes"
                probes.write_text("")
                for name in (*BOTS.values(), "bcs"):
                    (self.logs / (name + ".log")).touch()
                self.launch(command)
                self.assertEqual(len(probes.read_text().splitlines()), 5 if command.endswith("-bots") else 6)
                self.assertEqual((self.logs / "bcs.log").exists(), command != "clean")
                for name in BOTS.values():
                    self.assertEqual((self.logs / (name + ".log")).exists(), not command.startswith("clean"))

    def test_restart_ignores_destructive_override(self):
        self.launch("start")
        for profile in BOTS:
            path = self.root / (".openclaw-" + profile) / "openclaw.json"
            skill = self.root / "workspace" / profile / "workspace/skills/bcs-coordination/SKILL.md"
            self.assertTrue(skill.is_file())
            self.protect(skill, "custom skill " + profile)
            config = json.loads(path.read_text())
            self.assertEqual(config["channels"]["bcs"]["botId"], "saved-" + profile)
            config["meta"]["custom"] = profile
            self.protect(path, json.dumps(config))
        self.launch("clean-bots")
        self.launch("start-bots")

    def test_onboard_aliases_keep_sessions_even_on_rejection(self):
        self.assertIn("All bots onboarded!", self.launch("start-bots-onboard"))
        output = self.launch("start-bots+onboard", expected=1, REJECT_TOKEN="1")
        self.assertIn("refusing to clear session", output)
        self.assertIn(PURGE, output)

    def test_pending_purge_blocks_restart(self):
        self.protect(self.root / ".openclaw-ceo/.bcs/purge-pending.json", "{}")
        self.assertIn("Pending resident purge", self.launch("start-bots", expected=1))

    def test_unusable_session_cannot_trigger_reseeding(self):
        path = self.root / ".openclaw-customer-service/.bcs/session.json"
        self.protect(path, '{"bot_uuid":"saved-customer-service","token":""}')
        for command in ("start", "start-bots", "start-bots-onboard", "start-bots+onboard"):
            with self.subTest(command=command):
                self.assertIn("resident", self.launch(command, expected=1))
                self.assertFalse((self.root / ".openclaw-ceo/openclaw.json").exists())

    def test_malformed_session_does_not_hide_status(self):
        self.protect(self.root / ".openclaw-ceo/.bcs/session.json", '{"token":"dummy-session"')
        output = self.launch("status")
        self.assertEqual(output.count("lifecycle=resident"), 5)
        self.assertIn("bot_uuid unreadable", output)
        self.assertIn(PURGE, output)
        self.assertIn("resident", self.launch("start", expected=1))

    def test_status_and_help_without_installed_plugin(self):
        for command in ("status", "help", "--help", "-h"):
            with self.subTest(command=command):
                output = self.launch(command, BCN_PLUGIN_SOURCE="npm")
                self.assertIn(PURGE, output)
                if command == "status":
                    self.assertEqual(output.count("lifecycle=resident"), 5)
                    for profile in BOTS:
                        self.assertIn("saved-" + profile, output)
                else:
                    self.assertIn("force-stop-bots", output)
                    self.assertIn("clean-bots", output)


if __name__ == "__main__":
    unittest.main()
