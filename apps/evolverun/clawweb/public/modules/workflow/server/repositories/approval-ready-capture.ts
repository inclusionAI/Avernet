import type { IDatabase } from '@avernet/clawweb-shared/server/db'
import { approvalReadyCardSql, approvalReadyFlowSql } from './approval-ready-sql.js'
export { approvalReadyCardSql, approvalReadyFlowSql } from './approval-ready-sql.js'

type Driver = 'sqlite' | 'mysql2'
type Table = 'approval_cards' | 'flow_runs'
type Event = 'INSERT' | 'UPDATE' | 'DELETE'
const manifest = [
  ['approval_cards', 'INSERT', 'ar_v1_card_ai'], ['approval_cards', 'UPDATE', 'ar_v1_card_au'],
  ['approval_cards', 'DELETE', 'ar_v1_card_ad'], ['flow_runs', 'INSERT', 'ar_v1_run_ai'],
  ['flow_runs', 'UPDATE', 'ar_v1_run_au'], ['flow_runs', 'DELETE', 'ar_v1_run_ad'],
] as const satisfies readonly (readonly [Table, Event, string])[]

function definition(driver: Driver, generation: string, [table, event, name]: typeof manifest[number]) {
  const mysql = driver === 'mysql2'
  // InnoDB: use current reads even when the source transaction established an
  // older RR snapshot. AFTER triggers already own the modified source row. A
  // conflicting parent/child lock order may deadlock; retry the *transaction*,
  // never suppress a capture error or retry only the projection. SQLite has a
  // single writer, and reads its own writes within the firing statement.
  const lock = mysql ? ' LOCK IN SHARE MODE' : ''
  const raw = (x: string) => `CAST(${x} AS ${mysql ? 'BINARY' : 'BLOB'})`
  const differs = (a: string, b: string) => mysql ? `NOT (${a} <=> ${b})` : `${a} IS NOT ${b}`
  function changed(columns: string[], rawColumns: string[]) {
    return [...columns.map(c => differs(`OLD.${c}`, `NEW.${c}`)),
      ...rawColumns.map(c => differs(raw(`OLD.${c}`), raw(`NEW.${c}`)))].join(' OR ')
  }

  // The target owns its timestamps. Do not REPLACE it or UPDATE an unchanged
  // payload (even on a table with its own UPDATE trigger). SQLite can put the
  // exact change predicate on the conflict arm. MySQL uses a current PK probe
  // for equality; ON DUPLICATE KEY handles a changed or concurrent target.
  function project(id: string, bot: string, time: string, source: string, condition: string) {
    const same = `CAST(i.origin_bot_id AS BINARY) <=> CAST(${bot} AS BINARY) AND i.resolved_at <=> ${time}`
    const filter = mysql ? ` AND NOT EXISTS (SELECT 1 FROM approval_ready_index i WHERE i.card_id = ${id} AND ${same}${lock})` : ''
    const conflict = mysql ? 'ON DUPLICATE KEY UPDATE origin_bot_id = VALUES(origin_bot_id), resolved_at = VALUES(resolved_at)'
      : `ON CONFLICT(card_id) DO UPDATE SET origin_bot_id = excluded.origin_bot_id, resolved_at = excluded.resolved_at
WHERE ${differs(raw('origin_bot_id'), raw('excluded.origin_bot_id'))} OR ${differs('resolved_at', 'excluded.resolved_at')}`
    return `INSERT INTO approval_ready_index (card_id, origin_bot_id, resolved_at)
SELECT ${id}, ${bot}, ${time} FROM ${source} WHERE ${condition}${filter}${lock}
${conflict};`
  }

  // Match using the parent key's collation, just like the baseline. SQLite can
  // materialize this scoped ID list for PK deletes. MySQL 5.7 EXPLAIN for the
  // same IN-subquery instead scans the entire target (DEPENDENT SUBQUERY).
  // A scoped locking cursor + PK deletes avoids that scan, hints and joins.
  // Only FETCH may signal end-of-data; never swallow a DML error in a handler.
  function pruneRun(flow: string, condition: string) {
    const ids = `SELECT c.id FROM approval_cards c WHERE ${flow} = c.flow_id${condition}`
    return mysql ? `BEGIN
DECLARE victim BIGINT;
DECLARE finished BOOLEAN DEFAULT FALSE;
DECLARE victims CURSOR FOR ${ids}${lock};
OPEN victims;
prune_rows: LOOP
BEGIN
DECLARE CONTINUE HANDLER FOR SQLSTATE '02000' SET finished = TRUE;
FETCH victims INTO victim;
END;
IF finished THEN LEAVE prune_rows; END IF;
DELETE FROM approval_ready_index WHERE card_id = victim;
END LOOP;
CLOSE victims;
END;` : `DELETE FROM approval_ready_index WHERE card_id IN (${ids});`
  }
  const statements: string[] = []
  let guard = ''
  if (table === 'approval_cards') {
    if (event === 'UPDATE') {
      guard = changed(['id', 'resolved_at', 'processed_at'], ['flow_id', 'delivery_mode', 'status'])
      statements.push('DELETE FROM approval_ready_index WHERE card_id = OLD.id AND OLD.id <> NEW.id;')
    }
    if (event === 'DELETE') statements.push('DELETE FROM approval_ready_index WHERE card_id = OLD.id;')
    else {
      const condition = `r.flow_id = NEW.flow_id AND ${approvalReadyFlowSql('r')} AND ${approvalReadyCardSql('NEW')}`
      statements.push(`DELETE FROM approval_ready_index WHERE card_id = NEW.id AND NOT EXISTS (SELECT 1 FROM flow_runs r WHERE ${condition}${lock});`,
        project('NEW.id', 'r.origin_bot_id', 'NEW.resolved_at', 'flow_runs r', condition))
    }
  } else {
    if (event === 'UPDATE') {
      guard = `${changed(['flow_id'], ['origin_bot_id'])} OR ${differs(approvalReadyFlowSql('OLD'), approvalReadyFlowSql('NEW'))}`
      statements.push(pruneRun('OLD.flow_id', ` AND ${differs('OLD.flow_id', 'NEW.flow_id')}`))
    }
    if (event === 'DELETE') statements.push(pruneRun('OLD.flow_id', ''))
    else {
      statements.push(pruneRun('NEW.flow_id', ` AND (NOT ${approvalReadyFlowSql('NEW')} OR ${approvalReadyCardSql('c')} IS NOT TRUE)`),
        project('c.id', 'NEW.origin_bot_id', 'c.resolved_at', 'approval_cards c', `NEW.flow_id = c.flow_id AND ${approvalReadyFlowSql('NEW')} AND ${approvalReadyCardSql('c')}`))
    }
  }
  const actions = statements.join('\n')
  // The generation is a SQL literal, not a comment (which servers may strip).
  const stamp = `'approval-ready/v1:${generation}'`
  const body = `BEGIN\n${mysql ? 'DO' : 'SELECT'} ${stamp};\n${mysql && guard ? `IF ${guard} THEN\n${actions}\nEND IF;` : actions}\nEND`
  const ddl = `CREATE TRIGGER ${name} AFTER ${event} ON ${table} FOR EACH ROW${!mysql && guard ? ` WHEN ${guard}` : ''}\n${body}`
  return {body, ddl}
}

const validGeneration = (value: string) => typeof value === 'string' && value.length === 32 && /^[0-9a-f]+$/.test(value)

const catalogView = 'ar_v1_capture_catalog'
const catalogFunction = 'ar_v1_capture_definitions'

// A bare DEFINER view over I_S.TRIGGERS still filters by the invoking account
// on MySQL 5.7.24. A stored function enters its definer's security context AND
// its own schema (DATABASE()), even when the public view is schema-qualified.
// Only the DBA creates these objects; neither accepts an argument. Return live
// evidence, never persist a hash, a generation or a privileged "ready" bit.
function mysqlVerifierDDL(): string[] {
  // MySQL 5.7 uses these *plain* schema/table equalities to locate a single
  // table's metadata. A combined IN (...) or BINARY-only predicate can scan
  // every database. The additional BINARY filters still enforce exact scope.
  const branch = (table: Table) => {
    const names = manifest.filter(([source]) => source === table).map(([, , name]) => `'${name}'`).join(', ')
    return `SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE, ACTION_TIMING, EVENT_MANIPULATION, ACTION_STATEMENT
FROM information_schema.TRIGGERS WHERE EVENT_OBJECT_SCHEMA = DATABASE() AND EVENT_OBJECT_TABLE = '${table}'
  AND BINARY TRIGGER_SCHEMA = BINARY DATABASE() AND BINARY EVENT_OBJECT_SCHEMA = BINARY DATABASE()
  AND BINARY EVENT_OBJECT_TABLE = '${table}' AND BINARY TRIGGER_NAME IN (${names})`
  }
  return [
    `CREATE DEFINER=CURRENT_USER FUNCTION ${catalogFunction}() RETURNS LONGTEXT CHARACTER SET utf8mb4
NOT DETERMINISTIC READS SQL DATA SQL SECURITY DEFINER
RETURN (SELECT JSON_ARRAYAGG(JSON_OBJECT('name', TRIGGER_NAME, 'tbl', EVENT_OBJECT_TABLE,
  'timing', ACTION_TIMING, 'event', EVENT_MANIPULATION, 'body', ACTION_STATEMENT))
FROM (${branch('approval_cards')}
UNION ALL
${branch('flow_runs')}) AS capture_rows)`,
    `CREATE ALGORITHM=TEMPTABLE DEFINER=CURRENT_USER SQL SECURITY DEFINER VIEW ${catalogView}
AS SELECT ${catalogFunction}() AS definitions`,
  ]
}

/** Generate only; there is deliberately no DB handle or installer. For each
 * DBA-approved installation use ONE fresh random UUID (32 lowercase hex digits).
 * Submit each returned statement intact. Never reuse an old generation, even
 * on rollback. Invalidate and commit the readiness marker before any capture
 * or index maintenance; identical DDL reinstalled out-of-band is undetectable.
 * Assumes transactional tables, a unique flow key, one target PK (card_id),
 * compatible lossless bot/time columns and ordinary row DML (not TRUNCATE,
 * cascading FKs, disabled triggers or conflict-suppressing bulk loaders).
 * A mysql2 driver is NOT proof of InnoDB-equivalent behavior. In particular,
 * gate OceanBase installs on tenant-specific trigger, locking cursor, catalog
 * round-trip and concurrent rollback/commit tests. Otherwise remain on baseline.
 */
export function generateReadyCaptureDDL(driver: Driver, generation: string): readonly string[] {
  if (driver !== 'sqlite' && driver !== 'mysql2') throw new RangeError('Unsupported approval capture driver')
  if (!validGeneration(generation)) throw new RangeError('Invalid approval capture generation')
  const triggers = manifest.map(entry => definition(driver, generation, entry).ddl)
  return driver === 'mysql2' ? [...triggers, ...mysqlVerifierDDL()] : triggers
}

interface CatalogEntry { name: string; tbl: string; body: string | null; timing?: string; event?: string }

/** A single, uncached catalog read. Require the exact emitted text (including
 * literals, UPDATE guards and every statement); an unfamiliar equivalent
 * spelling is a safe false negative. Checking names or stripping comments,
 * case, or whitespace from arbitrary SQL would allow false positives.
 */
export async function readReadyCaptureGeneration(db: IDatabase): Promise<string | null> {
  if (db.dbType === 'noop') return null
  const mysql = db.dialect.driver === 'mysql2'
  let rows: CatalogEntry[]
  if (mysql) {
    // No direct catalog fallback, even when running the command as a DBA.
    // A restored base table containing an old result is not the verifier.
    const evidence = await db.query<{ definitions: string | null }>(`SELECT definitions FROM ${catalogView}
WHERE EXISTS (SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME = '${catalogView}' AND BINARY TABLE_SCHEMA = BINARY DATABASE()
  AND BINARY TABLE_NAME = '${catalogView}' AND TABLE_TYPE = 'VIEW')`)
    if (evidence.length !== 1 || typeof evidence[0].definitions !== 'string') return null
    const parsed: unknown = JSON.parse(evidence[0].definitions)
    if (!Array.isArray(parsed) || !parsed.every(row => row !== null && typeof row === 'object')) return null
    rows = parsed
  } else {
    const names = manifest.map(([, , name]) => name)
    rows = await db.query<CatalogEntry>(`SELECT name, tbl_name AS tbl, sql AS body FROM main.sqlite_master WHERE type = 'trigger' AND name IN (${names.map(() => '?').join(', ')})`, names)
  }
  if (rows.length !== manifest.length || typeof rows[0]?.body !== 'string') return null
  const generation = rows[0].body.match(/'approval-ready\/v1:([0-9a-f]{32})'/)?.[1]
  if (!generation) return null
  for (const entry of manifest) {
    const [table, event, name] = entry
    const row = rows.find(r => r.name === name)
    if (!row || row.tbl !== table) return null
    const expected = definition(mysql ? 'mysql2' : 'sqlite', generation, entry)
    if (mysql ? row.timing !== 'AFTER' || row.event !== event || row.body !== expected.body : row.body !== expected.ddl) return null
  }
  return generation
}

/** Without an expected generation this reports definition integrity ONLY, not
 * readiness or continuity. For routing/backfill, compare the locked marker's
 * generation and validate its completion state in the same transaction. */
export async function verifyReadyCapture(db: IDatabase, expectedGeneration?: string): Promise<boolean> {
  const actual = await readReadyCaptureGeneration(db)
  return actual !== null && (expectedGeneration === undefined || expectedGeneration === actual)
}
