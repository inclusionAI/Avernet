import type { IDatabase } from "../types.js";

// The direct INSERT already uses these legacy routing fields. Existing ClawWeb
// schemas have them; TaskGuard's standalone SQLite schema did not.
const columns = [
  ["credentials_json", "TEXT"],
  ["origin_bot_id", "VARCHAR(255)"],
  ["user_id", "VARCHAR(255)"],
  ["launch_origin_json", "TEXT NULL DEFAULT NULL"],
] as const;

// MySQL/shared deployments provision the same snapshot column via ClawWeb v163.
export const sqliteLaunchOriginMigration = {
  version: 38,
  description: "Capture original Bot and session at direct workflow registration",
  sqliteOnly: true,
  sql: columns.map(([name, type]) => `ALTER TABLE flow_runs ADD COLUMN ${name} ${type}`),
};

export async function applySqliteLaunchOriginMigration(tx: IDatabase): Promise<void> {
  const existing = await tx.query<{ name: string; type: string; notnull: number; pk: number; hidden: number; dflt_value: string | null }>(
    "PRAGMA table_xinfo(flow_runs)",
  );
  const byName = new Map(existing.map(column => [column.name.toLowerCase(), column]));
  const origin = byName.get("launch_origin_json");
  if (origin && (origin.type.toUpperCase() !== "TEXT" || origin.notnull || origin.pk || origin.hidden
    || (origin.dflt_value !== null && origin.dflt_value.toUpperCase() !== "NULL"))) {
    throw new Error("Incompatible flow_runs.launch_origin_json; expected an ordinary nullable TEXT column with NULL default");
  }
  for (const [i, [name]] of columns.entries()) {
    if (!byName.has(name)) await tx.exec(sqliteLaunchOriginMigration.sql[i]);
  }
}
