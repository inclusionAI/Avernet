import type Database from 'better-sqlite3';
import { migrationsV37To74 } from '../schema-v37-74.js';
import { migrationsV75To108 } from '../schema-v75-108.js';
import { sqliteTriggers } from '../schema.js';

/** Fill global v73/v95 tables omitted by narrow historical fixtures. */
export function legacyRetryTableStatements(): string[] {
  return [
    ...[migrationsV37To74.find(m => m.version === 73)!, migrationsV75To108.find(m => m.version === 95)!]
      .flatMap(migration => migration.sql),
    sqliteTriggers.find(ddl => ddl.includes('trg_flow_retry_requests_update'))!,
  ];
}

export function seedLegacyRetryTables(raw: Database.Database): void {
  for (const ddl of legacyRetryTableStatements()) raw.exec(ddl);
}
