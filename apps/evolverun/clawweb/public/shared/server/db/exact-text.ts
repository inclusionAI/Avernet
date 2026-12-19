import type { IDatabase } from '../db.js';

/** Compare trusted SQL expressions byte-for-byte under case-insensitive/padded collations. */
export function exactText(db: IDatabase, sqlExpression: string): string {
  return `CAST(${sqlExpression} AS ${db.dialect.driver === 'mysql2' ? 'BINARY' : 'BLOB'})`;
}
