import type { IDatabase } from '../db.js';
import { retryAuditMysqlDdl } from '../schema-retry-audit.js';

/** Minimal information_schema model for the two additive v162 tables only. */
export function retryAuditMysqlFixture() {
  const columns: Array<{
    table: string; name: string; data_type: string; column_type: string; max_length: number | null; is_nullable: string;
    column_default: string | null; collation: string | null; extra: string; generation_expression: string | null; server_version: string;
  }> = [];
  const indexes: Array<{ table: string; name: string; column_name: string; non_unique: number; sub_part: number | null; seq: number }> = [
    { table: 'flow_retry_requests', name: 'uk_flow_retry_requests_request_id', column_name: 'request_id', non_unique: 0, sub_part: null, seq: 1 },
  ];
  const tables = ['run_logs', 'flow_retry_requests', 'flow_runs'].map(name => ({ name, engine: 'InnoDB' }));
  return {
    columns, indexes, tables,
    execute(sql: string): boolean {
      if (!retryAuditMysqlDdl.includes(sql)) return false;
      const column = /^ALTER TABLE (\w+) ADD COLUMN (\w+) (\w+)(?:\((\d+)\))?/.exec(sql);
      if (column) {
        const [, table, name, type, length] = column;
        columns.push({ table, name, data_type: type.toLowerCase(), column_type: type.toLowerCase(), max_length: length ? Number(length) : null,
          is_nullable: 'YES', column_default: null, collation: sql.includes('ascii_bin') ? 'ascii_bin' : null,
          extra: '', generation_expression: '', server_version: '8.4.0' });
      } else {
        const [, table, name, list] = /^ALTER TABLE (\w+) ADD UNIQUE KEY (\w+) \((.*)\)$/.exec(sql)!;
        list.split(', ').forEach((column_name, i) => indexes.push({ table, name, column_name, non_unique: 0, sub_part: null, seq: i + 1 }));
      }
      return true;
    },
    read<T>(sql: string, params?: unknown[]): T[] | undefined {
      if (sql.includes('information_schema.TABLES') && sql.includes("TABLE_NAME IN ('run_logs'")) return tables as T[];
      if (!['run_logs', 'flow_retry_requests'].includes(String(params?.[0]))) return undefined;
      if (sql.includes('information_schema.COLUMNS')) return columns.filter(c => c.table === params?.[0]) as T[];
      if (sql.includes('information_schema.STATISTICS')) return indexes.filter(index => index.table === params?.[0]) as T[];
      return undefined;
    },
  };
}

export function preprovisionRetryAuditForMysqlMock(db: IDatabase) {
  const fixture = retryAuditMysqlFixture();
  retryAuditMysqlDdl.forEach(ddl => fixture.execute(ddl));
  const query = db.query.bind(db);
  db.query = async <T>(sql: string, params?: unknown[]) => fixture.read<T>(sql, params) ?? (params === undefined ? query<T>(sql) : query<T>(sql, params));
}
