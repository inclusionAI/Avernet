/**
 * SchemaMigrator — manages database schema versions.
 *
 * Reads/writes a `schema_version` table, applies migrations in order,
 * and adapts SQLite/MySQL syntax differences.
 */
import type { IDatabase, Row } from "./types.js";
import { applyApprovalCardSnapshotMigration, approvalCardSnapshotMigrations, assertApprovalCardSnapshotSchema } from "./migrations/approval-card-snapshot.js";
import { applySqliteLaunchOriginMigration, sqliteLaunchOriginMigration } from "./migrations/launch-origin.js";
import { adaptDdl, migrations, type DbType } from "./schema.js";

const SCHEMA_VERSION_TABLE_SQL = `CREATE TABLE IF NOT EXISTS schema_version (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  version INTEGER NOT NULL,
  description TEXT,
  gmt_create INTEGER NOT NULL DEFAULT (unixepoch()),
  gmt_modified INTEGER NOT NULL DEFAULT (unixepoch())
)`;

export class SchemaMigrator {
  constructor(
    private db: IDatabase,
    private dbType: DbType,
  ) {}

  /**
   * Run all pending migrations. Creates the schema_version table if needed.
   * Each migration uses a transaction. SQLite DDL rolls back on failure;
   * MySQL DDL may auto-commit, so compatible partial additions can be retried.
   */
  async migrate(): Promise<void> {
    await this.ensureSchemaVersionTable();
    const currentVersion = await this.getCurrentVersion();

    const pending = migrations.filter((m) => m.version > currentVersion);
    const snapshot = approvalCardSnapshotMigrations[0];
    // A shared ClawWeb ledger may have higher or colliding version numbers.
    // Adopt only this exact new migration, not the engine's historical DDL.
    if (currentVersion >= snapshot.version) {
      const installed = await this.db.query<Row>(
        "SELECT version FROM schema_version WHERE version = ? AND description = ?",
        [snapshot.version, snapshot.description],
      );
      if (installed.length === 0) pending.push(snapshot);
      else await assertApprovalCardSnapshotSchema(this.db, this.dbType);
    }
    if (pending.length === 0) return;

    for (const migration of pending) {
      await this.applyMigration(migration);
    }
  }

  /** Get the current schema version (0 if no migrations applied yet). */
  async getCurrentVersion(): Promise<number> {
    try {
      const rows = await this.db.query<Row & { version: number }>(
        "SELECT MAX(version) AS version FROM schema_version",
      );
      if (rows.length === 0 || rows[0].version == null) return 0;
      return rows[0].version as number;
    } catch (error) {
      // Only a genuinely absent ledger means version zero. Permission/connection
      // failures must not masquerade as an empty database.
      const err = error as { code?: string; message?: string };
      if (this.dbType === "sqlite" && err.code === "ERR_SQLITE_ERROR"
        && err.message === "no such table: schema_version") return 0;
      if (this.dbType === "mysql" && err.code === "ER_NO_SUCH_TABLE") return 0;
      throw error;
    }
  }

  private async ensureSchemaVersionTable(): Promise<void> {
    try {
      // A successful read proves even an empty managed ledger exists. MySQL
      // still requires CREATE privileges for CREATE TABLE IF NOT EXISTS.
      await this.db.query("SELECT MAX(version) AS version FROM schema_version");
      return;
    } catch (error) {
      const err = error as { code?: string; message?: string };
      const missing = this.dbType === "sqlite"
        ? err.code === "ERR_SQLITE_ERROR" && err.message === "no such table: schema_version"
        : err.code === "ER_NO_SUCH_TABLE";
      if (!missing) throw error;
    }
    await this.db.exec(adaptDdl(SCHEMA_VERSION_TABLE_SQL, this.dbType));
  }

  private async applyMigration(migration: { version: number; description: string; sql: string[]; sqliteOnly?: boolean; mysqlOnly?: boolean }): Promise<void> {
    // Skip migrations that don't apply to the current DB type
    if (migration.sqliteOnly && this.dbType !== "sqlite") return;
    if (migration.mysqlOnly && this.dbType !== "mysql") return;

    const adaptedSql = migration.sql.map((s) => adaptDdl(s, this.dbType));

    try {
      await this.db.transaction(async (tx) => {
        if (migration.version === approvalCardSnapshotMigrations[0].version) {
          await applyApprovalCardSnapshotMigration(tx, this.dbType, adaptedSql);
        } else if (migration.version === sqliteLaunchOriginMigration.version) {
          await applySqliteLaunchOriginMigration(tx);
        } else {
          for (const ddl of adaptedSql) await tx.exec(ddl);
        }
        await tx.exec(
          "INSERT INTO schema_version (version, description) VALUES (?, ?)",
          [migration.version, migration.description],
        );
      });
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      console.error(
        `[db] Migration v${migration.version} (${migration.description}) failed: ${msg}. ` +
          "Schema version not updated; SQLite DDL rolls back, MySQL DDL may persist.",
      );
      throw error;
    }
  }
}
