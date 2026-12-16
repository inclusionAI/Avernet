import { createHash } from 'node:crypto'
import type { IDatabase } from '@avernet/clawweb-shared/server/db'

// Both owner columns drive =, = '' and LIKE ... ESCAPE '!'. A narrower index
// predicate silently drops candidates before any authoritative parent recheck.
// The parent key is also compared to a child column (capture/baseline) and to
// a bound string (ready reader). Keep the database's semantics, not JS folding.
const comparisons = [
  ['flow_runs', 'origin_bot_id'], ['approval_ready_index', 'origin_bot_id'],
  ['flow_runs', 'flow_id'], ['approval_cards', 'flow_id'],
] as const

// STRICT storage, not INTEGER affinity alone, proves values already stored and
// future writes sort as signed 64-bit integers (or NULL). Never scan user rows
// or certify a loose legacy table based on today's sample of values.
function sqliteOrdering(table: 'approval_cards' | 'approval_ready_index', id: 'id' | 'card_id') {
  return `EXISTS (SELECT 1 FROM pragma_table_list WHERE schema='main' AND name='${table}' AND type='table' AND strict=1)
    AND (SELECT COUNT(*)=2 AND SUM(name='${id}' AND pk=1)=1 AND SUM(name='resolved_at' AND pk=0 AND [notnull]=0)=1
      FROM pragma_table_xinfo('${table}', 'main') WHERE name IN ('${id}','resolved_at') AND type='INTEGER' AND hidden=0)
    AND NOT EXISTS (SELECT 1 FROM pragma_table_xinfo('${table}', 'main') WHERE pk>1)`
}

async function sqliteComparisons(tx: IDatabase) {
  // table_xinfo omits column collations; index_xinfo reports the *index's*
  // override, not necessarily the column's. Ask SQLite to compile, NOT run,
  // bare-column comparisons, even on an empty table. Admit only this known
  // ordinary table-scan bytecode shape; a new compiler shape stays offline.
  const sql = comparisons.map(([table, column]) =>
    `SELECT 1 FROM ${table} NOT INDEXED WHERE ${column} = ?`).join(' UNION ALL ')
  const plan = await tx.query<{ opcode: string; p3: number; p4: string | null; p5: number }>(
    `EXPLAIN ${sql}`, comparisons.map(() => ''))
  const branch = ['OpenRead', 'Rewind', 'Column', 'Ne', 'Integer', 'ResultRow', 'Next']
  const shape = ['Init', ...comparisons.flatMap(() => branch), 'Halt', 'Transaction', ...comparisons.map(() => 'Variable'), 'Goto']
  if (plan.length !== shape.length || !plan.every((op, i) => op.opcode === shape[i])) return null
  const collations = comparisons.map((_, i) => {
    const start = 1 + i * branch.length
    const cmp = plan[start + 3]
    // OpenRead P3=0 is main (not a temp shadow). Ne P5=0x52 is TEXT
    // affinity + JUMPIFNULL; P4 names the resolved comparator and encoding.
    return plan[start].p3 === 0 && cmp.p5 === 0x52 && /^(BINARY|NOCASE|RTRIM)-8$/.test(cmp.p4 ?? '') ? cmp.p4 : null
  })
  if (collations.some(c => !c) || collations[0] !== collations[1]) return null
  // Both flow keys have TEXT affinity. SQLite always takes the *left*
  // parent's collation here, even if the child declares a different one.
  // LIKE is connection-wide and both sides use the identical escaped pattern.
  // A unique index may itself override the column collation! Multiple parents
  // under the baseline's equality cannot be represented by one indexed owner.
  const version = await tx.query<{ schema_version: number }>(`SELECT schema_version FROM main.pragma_schema_version
    WHERE NOT EXISTS (SELECT 1 FROM temp.sqlite_schema WHERE type IN ('table','view')
      AND name COLLATE NOCASE IN ('flow_runs','approval_cards','approval_ready_index','schema_version'))
    AND ${sqliteOrdering('approval_cards', 'id')} AND ${sqliteOrdering('approval_ready_index', 'card_id')}
    AND EXISTS (SELECT 1 FROM pragma_index_list('flow_runs', 'main') AS idx WHERE idx.[unique]=1 AND idx.partial=0
      AND (SELECT COUNT(*)=1 AND MAX(name='flow_id' AND coll=? COLLATE NOCASE)
        FROM pragma_index_xinfo(idx.name, 'main') WHERE [key]=1))`, [collations[2].slice(0, -2)])
  if (version.length !== 1 || !Number.isSafeInteger(version[0].schema_version)) return null
  return ['sqlite-strict-int64-v1', version[0].schema_version, ...collations]
}

async function mysqlComparisons(tx: IDatabase) {
  // Acquire transaction-duration metadata locks on the actual tables BEFORE
  // reading their catalog. Three empty single-table branches read no data,
  // without a join or a lock on ordinary writers.
  await tx.query(`SELECT 1 FROM flow_runs WHERE 1=0 UNION ALL
    SELECT 1 FROM approval_cards WHERE 1=0 UNION ALL SELECT 1 FROM approval_ready_index WHERE 1=0`)
  const columns = [...comparisons, ['approval_cards', 'status'], ['approval_cards', 'delivery_mode'], ['flow_runs', 'status']]
  const numeric = [['approval_cards', 'id'], ['approval_ready_index', 'card_id'], ['approval_cards', 'resolved_at'], ['approval_ready_index', 'resolved_at']]
  type Metadata = { tbl: string; col: string; charset: string; coll: string; size: number; kind: string; declaration: string; nullable: string; extra: string }
  const catalog = 'TABLE_SCHEMA = DATABASE() AND BINARY TABLE_SCHEMA = BINARY DATABASE()'
  // Count complete unique indexes, not individual PRI/UNI column flags (a
  // composite index does not prove that one card or parent has a unique key).
  const unique = (table: string, col: string) => `EXISTS (SELECT 1 FROM information_schema.STATISTICS
    WHERE ${catalog} AND TABLE_NAME='${table}' AND BINARY TABLE_NAME='${table}' AND NON_UNIQUE=0
    GROUP BY INDEX_NAME HAVING COUNT(*)=1 AND MAX(COLUMN_NAME='${col}' AND SUB_PART IS NULL))`
  const rows = await tx.query<Metadata>(`SELECT TABLE_NAME AS tbl, COLUMN_NAME AS col, DATA_TYPE AS kind,
    CHARACTER_SET_NAME AS charset, COLLATION_NAME AS coll, CHARACTER_MAXIMUM_LENGTH AS size,
    COLUMN_TYPE AS declaration, IS_NULLABLE AS nullable, EXTRA AS extra FROM information_schema.COLUMNS WHERE ${catalog}
    AND TABLE_NAME IN ('flow_runs','approval_cards','approval_ready_index') AND (
      (TABLE_NAME = 'flow_runs' AND COLUMN_NAME IN ('origin_bot_id','flow_id','status')) OR
      (TABLE_NAME = 'approval_cards' AND COLUMN_NAME IN ('flow_id','status','delivery_mode','id','resolved_at')) OR
      (TABLE_NAME = 'approval_ready_index' AND COLUMN_NAME IN ('origin_bot_id','card_id','resolved_at')))
    AND ${unique('flow_runs', 'flow_id')} AND ${unique('approval_cards', 'id')} AND ${unique('approval_ready_index', 'card_id')}`)
  if (rows.length !== columns.length + numeric.length) return null
  const lookup = ([t,c]: string[]) => rows.find(r => r.tbl === t && r.col === c)
  const fields = columns.map(lookup), ordering = numeric.map(lookup)
  if (!fields.every(r => r && r.kind === 'varchar' && r.extra === '' && (r.nullable === 'YES' || r.nullable === 'NO')
    && typeof r.charset === 'string' && !!r.charset
    && typeof r.coll === 'string' && r.coll.startsWith(`${r.charset}_`) && r.coll.length > r.charset.length + 1
    && Number.isSafeInteger(r.size) && r.size > 0)) return null
  // CAST(? AS SIGNED) and the exact decimal cursor only model signed BIGINT.
  // Reject unsigned/zerofill, non-integers, generated values and a target
  // auto_increment that could silently remap the source's explicit zero ID.
  if (!ordering.every((r,i) => r && r.kind === 'bigint' && /^bigint(?:\(\d+\))?$/.test(r.declaration)
    && r.nullable === (i < 2 ? 'NO' : 'YES') && (r.extra === '' || (i === 0 && r.extra === 'auto_increment')))) return null
  const [owner, index, parent, child] = fields
  // Equal coercibility between two columns can select a binary collation or
  // force charset conversion; column vs parameter does not follow that rule.
  if (owner.charset !== index.charset || owner.coll !== index.coll || index.size < owner.size || (owner.nullable === 'YES' && index.nullable !== 'YES')
    || parent.charset !== child.charset || parent.coll !== child.coll) return null
  return ['mysql-signed-int64-v1', ...fields.map(r => [r.charset, r.coll, r.size, r.nullable]), ...ordering.map(r => [r.declaration, r.nullable, r.extra])]
}

/** Uncached, in the transaction that consumes or advances the checkpoint.
 * Bind progress to the comparison rules that created it: checking only that
 * two columns match *today* does not cover a coordinated collation change. */
export async function readyComparisonSignature(tx: IDatabase): Promise<string | null> {
  const metadata = tx.dbType === 'sqlite' && tx.dialect.driver === 'better-sqlite3' ? await sqliteComparisons(tx)
    : (tx.dbType === 'mysql' || tx.dbType === 'zdas') && tx.dialect.driver === 'mysql2' ? await mysqlComparisons(tx) : null
  return metadata && createHash('sha256').update(JSON.stringify(metadata)).digest('hex')
}
