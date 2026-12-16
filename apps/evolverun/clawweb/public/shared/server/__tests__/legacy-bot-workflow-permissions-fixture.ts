import type Database from 'better-sqlite3';
import { migrationsV1To36 } from '../schema-v1-36.js';
import { sqliteTriggers } from '../schema.js';

/** Restore the v18 permission schema omitted by partial historical fixtures, without advancing their ledger. */
export function legacyBotWorkflowPermissionStatements(): string[] {
  return [
    ...migrationsV1To36.find(migration => migration.version === 18)!.sql,
    sqliteTriggers.find(ddl => ddl.includes('trg_bot_workflow_permissions_update'))!,
  ];
}

export function seedLegacyBotWorkflowPermissions(raw: Database.Database): void {
  for (const ddl of legacyBotWorkflowPermissionStatements()) raw.exec(ddl);
}
