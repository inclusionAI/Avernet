import type { IDatabase, Row } from "../types.js";

const columns = ["params_json", "input_json", "input_snapshot_at", "notification_ids", "notification_names"] as const;
const columnType = (name: string, dialect: "sqlite" | "mysql") =>
  name === "input_snapshot_at" ? dialect === "sqlite" ? "INTEGER" : "BIGINT"
    : dialect === "mysql" && (name === "params_json" || name === "input_json") ? "MEDIUMTEXT" : "TEXT";
const statements = (dialect: "sqlite" | "mysql") => columns.map((name) =>
  `ALTER TABLE approval_cards ADD COLUMN ${name} ${columnType(name, dialect)} NULL DEFAULT NULL`);

/** Additive only: historical cards stay NULL; never backfill from mutable runs. */
export const approvalCardSnapshotMigrations = [{
  version: 37,
  description: "Freeze sanitized approval launch inputs and notification recipients",
  sql: statements("mysql"),
}];

const inspectColumns = (db: IDatabase, dialect: "sqlite" | "mysql") =>
  db.query<Row>(dialect === "sqlite" ? "PRAGMA table_xinfo(approval_cards)" : "SHOW COLUMNS FROM approval_cards");

function validateColumns(rows: Row[], dialect: "sqlite" | "mysql", requireAll: boolean) {
  if (rows.length === 0) throw new Error("approval_cards schema metadata is missing");
  const present = new Set<string>();
  for (const name of columns) {
    const matching = rows.filter((row) => String(dialect === "sqlite" ? row.name : row.Field).toLowerCase() === name);
    if (matching.length === 0 && !requireAll) continue;
    if (matching.length !== 1) throw new Error(`Missing or ambiguous approval_cards.${name} metadata`);
    const row = matching[0];
    const type = String(dialect === "sqlite" ? row.type : row.Type).trim().toUpperCase();
    const compatibleType = name === "input_snapshot_at"
      ? dialect === "sqlite" ? /^(INTEGER|BIGINT)$/.test(type) : /^BIGINT(?:\(\d+\))?$/.test(type)
      : type === columnType(name, dialect);
    const compatible = dialect === "sqlite"
      ? row.notnull === 0 && row.pk === 0 && row.hidden === 0
        && (row.dflt_value === null || (typeof row.dflt_value === "string" && row.dflt_value.trim().toUpperCase() === "NULL"))
      : row.Null === "YES" && row.Default === null && row.Extra === "" && row.Key === "";
    if (!compatibleType || !compatible) {
      throw new Error(`Incompatible approval_cards.${name}; expected ordinary nullable ${columnType(name, dialect)} with NULL default`);
    }
    present.add(name);
  }
  return present;
}

/** A ledger marker alone cannot attest MEDIUMTEXT capacity or writable columns. */
export async function assertApprovalCardSnapshotSchema(db: IDatabase, dialect: "sqlite" | "mysql"): Promise<void> {
  validateColumns(await inspectColumns(db, dialect), dialect, true);
}

/** Only this new migration may adopt owner-installed columns, never arbitrary DDL. */
export async function applyApprovalCardSnapshotMigration(
  tx: IDatabase, dialect: "sqlite" | "mysql", ddl: readonly string[],
): Promise<void> {
  const expected = statements(dialect);
  if (ddl.length !== expected.length || ddl.some((sql, i) => sql !== expected[i])) {
    throw new Error("Unexpected approval snapshot DDL; refusing schema adoption");
  }
  // Preflight all existing columns before issuing any DDL (MySQL DDL auto-commits).
  const present = validateColumns(await inspectColumns(tx, dialect), dialect, false);
  for (const [i, name] of columns.entries()) {
    if (!present.has(name)) await tx.exec(ddl[i]);
  }
  // Never acknowledge a no-op/incorrect adapter or a partially installed schema.
  await assertApprovalCardSnapshotSchema(tx, dialect);
}
