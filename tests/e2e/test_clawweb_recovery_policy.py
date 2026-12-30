"""Keep the two-module review boundary intact as ClawWeb evolves."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CW = "apps/evolverun/clawweb"
INSIGHT = f"{CW}/public/modules/clawinsight"
RECOVERY = f"{INSIGHT}/server/services/repair/session-recovery"


def test_recovery_guard_overlaps_only_protected_paths():
    policies = ROOT / ".github/auto-merge"
    general = yaml.safe_load((policies / "clawweb.yml").read_text())
    guard = yaml.safe_load((policies / "clawweb-recovery.yml").read_text())
    assert general["enabled"] and guard["enabled"]
    assert general["module"] != guard["module"]
    assert guard["allow_cross_module"] is False
    assert f"{CW}/**" in general["paths"]
    assert all(pattern.startswith(f"{CW}/") for pattern in guard["paths"])

    # Check the current files, including new service files with unrecognized names.
    # Expand trailing directory globs explicitly on Python versions before 3.13.
    protected = set()
    for pattern in guard["paths"]:
        files = ROOT.glob(pattern + "/*" if pattern.endswith("/**") else pattern)
        protected.update(path for path in files if path.is_file())

    read_only = ROOT / RECOVERY / "task-list.ts"
    assert read_only.is_file() and read_only not in protected
    listing = ROOT / INSIGHT / "web/pages/InsightCenter/monitoring/session-recovery/SessionRecoveryList.tsx"
    assert listing.is_file() and listing not in protected
    assert not any((ROOT / CW / "public/modules/workflow") in path.parents for path in protected)
    core = {p for p in (ROOT / RECOVERY).rglob("*.ts") if "__tests__" not in p.parts}
    assert core - {read_only} <= protected
    for path in (
        "server/routes/session-recovery.ts",
        "server/repositories/monitoring-bot-directory.ts",
        "server/repositories/monitoring-page-recovery-summaries.ts",
        "server/repositories/monitoring-records-repository.ts",
        "server/services/monitoring/browser-validation.ts",
        "server/services/monitoring/records.ts",
        "server/services/monitoring/tc-catalog.ts",
        "server/services/repair/common/runtime-agent.ts",
        "server/services/monitoring/session-recovery-trigger.ts",
        "server/repositories/repair/session-recovery-task-repository.ts",
        "web/pages/InsightCenter/monitoring/session-recovery/SessionRecoveryDetail.tsx",
    ):
        assert ROOT / INSIGHT / path in protected

    # Either file alone must overlap the general policy and block auto-merge.
    for path in (
        "public/shared/server/schema-distributed-lock.ts",
        "scripts/sql/distributed-locks-v158.mysql.sql",
    ):
        assert ROOT / CW / path in protected
