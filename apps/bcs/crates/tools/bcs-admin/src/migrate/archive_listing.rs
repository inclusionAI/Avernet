//! A forward prerequisite of the frozen MySQL 052. The planner, SQL emitter
//! and executor use the same order, including for an explicit `--only 52`.
use super::*;

const NAME: &str = "fsm_archive_listing_bootstrap";
const ORIGINAL_052: &str = "3ab591b425038c6179ca46276216fba27e877cf16bec7ec539794f1e6cb78332";

pub(super) fn is_frozen_archive(m: &Migration) -> bool {
    m.number == 52 && m.name == "fsm_task_artifacts" && sha256_hex(m.sql.as_bytes()) == ORIGINAL_052
}

pub(super) fn order_prerequisite(dir: &Path, migrations: &mut Vec<Migration>) -> Result<()> {
    // A custom migration set need not share the bundled migration numbers.
    let Some(index) = migrations.iter().position(is_frozen_archive) else {
        return Ok(());
    };
    let prerequisite = if let Some(pos) = migrations.iter().position(|m| m.number == 54) {
        let migration = migrations.remove(pos);
        anyhow::ensure!(migration.name == NAME, "052 requires 054_{NAME}.sql");
        migration
    } else {
        let path = dir.join(format!("054_{NAME}.sql"));
        let sql = fs::read_to_string(&path)
            .with_context(|| format!("052 requires {}", path.display()))?;
        Migration {
            number: 54,
            name: NAME.into(),
            path,
            sql,
        }
    };
    migrations.insert(index, prerequisite);
    Ok(())
}
