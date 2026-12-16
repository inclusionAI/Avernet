import assert from 'node:assert/strict';
import test from 'node:test';
import mysql from 'mysql2/promise';
import { MysqlDatabase } from '../../../public/shared/dist/server/db/mysql-database.js';
import { ApprovalPollUnavailable, createReadyPoller } from '../../../public/modules/workflow/dist/server/services/approval-ready-polling.js';
import { readApprovalBaseline } from '../../../public/modules/workflow/dist/server/repositories/approval-ready-read.js';
import { ApprovalCardRepository } from '../../../public/modules/workflow/dist/server/repositories/approval-card-repository.js';
import { invoke, output } from './helpers.mjs';
import { startMysql57 } from './mysql57-daemon.mjs';

// EXPLAIN on the public view does not show the SQL inside its function. Read
// the installed RETURN expression and explain that exact SELECT as its actual
// definer, in its own default schema, without adding grants to runtime users.
async function explainInstalledVerifier(socket, database) {
  const conn = await mysql.createConnection({ socketPath: socket, database, user: 'ar_install' });
  try {
    const [[routine]] = await conn.query(`SELECT ROUTINE_DEFINITION AS body, DEFINER AS definer,
      CURRENT_USER() AS identity, DATABASE() AS db FROM information_schema.ROUTINES
      WHERE ROUTINE_SCHEMA = DATABASE() AND ROUTINE_TYPE = 'FUNCTION' AND ROUTINE_NAME = 'ar_v1_capture_definitions'`);
    assert.equal(routine.definer, routine.identity);
    assert.equal(routine.db, database);
    const select = /^RETURN\s*\((SELECT\b[\s\S]+)\)$/i.exec(routine.body)?.[1];
    assert.ok(select, 'expected one installed RETURN (SELECT ...) expression');
    const [plan] = await conn.query(`EXPLAIN ${select}`);
    const scans = plan.filter(row => row.table === 'TRIGGERS').map(row => row.Extra);
    assert.doesNotMatch(JSON.stringify(plan), /Scanned all databases/i);
    assert.equal(scans.length, 2, 'expected one TRIGGERS lookup per source table');
    for (const extra of scans) assert.match(extra, /\bScanned 0 databases\b/i, 'expected an exact schema/table lookup');
    return { definer: routine.definer, scans };
  } finally { await conn.end(); }
}

test('compiled operator → MySQL 5.7 capture/backfill → shadow/ready → consumption and invalidation', async t => {
  const { dba, socket, version } = await startMysql57(t);
  const database = 'approval_fixture';
  dba(`CREATE DATABASE ${database} CHARACTER SET utf8mb4`);
  const pool = mysql.createPool({ user: 'ar_serve', socketPath: socket, database, connectionLimit: 2 });
  const db = new MysqlDatabase(pool, 'mysql');
  t.after(() => db.close());
  const env = { DATABASE_MODE: 'mysql', ZDAS_SOCKET: socket, ZDAS_USER: 'ar_worker', ZDAS_DATABASE: database };
  const status = () => output(['status'], env).then(JSON.parse);
  const ids = rows => rows.map(r => r.id);
  // Model only the four existing tables needed here; there is no deployment DDL
  // or fixture-creation entry point in the operator command.
  dba(`CREATE TABLE schema_version (id BIGINT PRIMARY KEY, version INT, description TEXT) ENGINE=InnoDB;
    INSERT INTO schema_version VALUES (55,55,'existing');
    CREATE TABLE flow_runs(flow_id VARCHAR(80) PRIMARY KEY, origin_bot_id VARCHAR(80), status VARCHAR(32), completed_at BIGINT) ENGINE=InnoDB;
    CREATE TABLE approval_cards(id BIGINT PRIMARY KEY, flow_id VARCHAR(80), node_id VARCHAR(80), workflow_id VARCHAR(80), workflow_title VARCHAR(80),
      approval_type VARCHAR(32), message TEXT, card_fields_json TEXT, approver_ids TEXT, approver_names TEXT, approval_policy TEXT,
      approved_by TEXT, rejected_by TEXT, status VARCHAR(32), delivery_mode VARCHAR(32), created_at BIGINT, resolved_at BIGINT,
      comment TEXT, gmt_create BIGINT, gmt_modified BIGINT, processed_at BIGINT, KEY(flow_id,node_id)) ENGINE=InnoDB;
    CREATE TABLE approval_ready_index(card_id BIGINT PRIMARY KEY, origin_bot_id VARCHAR(80), resolved_at BIGINT,
      KEY ready_time(resolved_at,card_id), KEY ready_owner(origin_bot_id,resolved_at,card_id)) ENGINE=InnoDB;
    INSERT INTO flow_runs VALUES ('a','bot:owner','running',NULL), ('b','other','running',NULL), ('h',NULL,NULL,NULL), ('c','bot',' COMPLETED ',NULL);
    INSERT INTO approval_ready_index VALUES (999,'stale',1), (1,'obsolete',100);`, database);
  const history = Array.from({ length: 128 }, (_, n) => [n + 1, ['a','b','h','c','missing'][n % 5],
    n % 2 ? 'approved' : 'rejected', 'card-web', n % 7 ? n % 4 : null, n > 11 ? 42 : null]);
  dba(mysql.format('INSERT INTO approval_cards(id,flow_id,status,delivery_mode,resolved_at,processed_at) VALUES ?', [history]), database);
  // No schema-wide DML/DDL (or temporary tables that could shadow the view).
  dba(`CREATE USER 'ar_install'@'localhost'; CREATE USER 'ar_serve'@'localhost'; CREATE USER 'ar_worker'@'localhost';
    GRANT CREATE ROUTINE, CREATE VIEW ON ${database}.* TO 'ar_install'@'localhost';
    GRANT SELECT, TRIGGER ON flow_runs TO 'ar_install'@'localhost';
    GRANT SELECT, TRIGGER ON approval_cards TO 'ar_install'@'localhost';
    GRANT SELECT, INSERT, UPDATE, DELETE ON approval_ready_index TO 'ar_install'@'localhost';
    GRANT SELECT ON flow_runs TO 'ar_serve'@'localhost', 'ar_worker'@'localhost';
    GRANT SELECT ON approval_cards TO 'ar_serve'@'localhost', 'ar_worker'@'localhost';
    GRANT UPDATE(processed_at) ON approval_cards TO 'ar_serve'@'localhost';
    GRANT SELECT ON schema_version TO 'ar_serve'@'localhost';
    GRANT SELECT, UPDATE(description), DELETE ON schema_version TO 'ar_worker'@'localhost';
    GRANT SELECT ON approval_ready_index TO 'ar_serve'@'localhost';
    GRANT SELECT, INSERT, UPDATE, DELETE ON approval_ready_index TO 'ar_worker'@'localhost'`, database);
  const events = [], observed = [];
  // Trace a real read transaction so EXPLAIN uses the exact executed statement
  // and bound values, not a hand-written approximation.
  const tracingQuery = connection => async (sql, args) => { observed.push([sql, args]); return connection.query(sql, args); };
  const trace = { ...db, query: tracingQuery(db), transaction: (fn, opts) => db.transaction(tx => fn({
    ...tx, query: tracingQuery(tx),
  }), opts) };
  const ready = createReadyPoller(trace, 'ready', undefined, e => events.push(e));
  const shadow = createReadyPoller(db, 'shadow', undefined, e => events.push(e));
  const baseline = bot => readApprovalBaseline(db, 50, bot);
  const before = await baseline('bot');
  assert.ok(before.length > 1 && before.length < 12);
  async function rejectsReady(signal, bot) {
    events.length = 0;
    observed.length = 0;
    await assert.rejects(ready(50, bot), ApprovalPollUnavailable);
    assert.deepEqual(events.splice(0), [signal]);
    assert.ok(!observed.some(([sql]) => /FROM approval_cards ac\s+WHERE[\s\S]+AND EXISTS/.test(sql)),
      'ready mode must never retry the baseline query');
  }
  await rejectsReady('notReady', 'bot');
  assert.equal((await invoke(['status'], env)).code, 1); // verifier not installed yet
  assert.equal((await invoke(['print-seed'], env)).code, 1);
  // DBA intentionally runs the printed *client* script; the CLI never executes DDL.
  const ddl = await output(['print-ddl', 'mysql']);
  dba(ddl, database, 'ar_install');
  dba(`REVOKE CREATE ROUTINE, CREATE VIEW ON ${database}.* FROM 'ar_install'@'localhost';
    REVOKE ALTER ROUTINE ON FUNCTION ar_v1_capture_definitions FROM 'ar_install'@'localhost'`, database);
  const verifierPlan = await explainInstalledVerifier(socket, database);
  dba(`ALTER USER 'ar_install'@'localhost' ACCOUNT LOCK;
    GRANT SELECT ON ar_v1_capture_catalog TO 'ar_serve'@'localhost', 'ar_worker'@'localhost'`, database);
  // Even a differently selected schema and an unrelated trigger on the same
  // source cannot change the six rows of this schema's verifier.
  dba('CREATE TRIGGER fixture_unrelated BEFORE DELETE ON flow_runs FOR EACH ROW DO 1', database);
  for (const user of ['ar_worker', 'ar_serve']) {
    // Neither user can see the six raw trigger rows or invoke the helper directly.
    assert.equal(dba('SELECT COUNT(*) AS n FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE()', database, user), 'n\n0\n');
    assert.equal(dba(`SELECT JSON_LENGTH(definitions) AS n FROM ${database}.ar_v1_capture_catalog`, 'information_schema', user), 'n\n6\n');
    assert.doesNotMatch(dba('SHOW GRANTS', database, user), /\b(TRIGGER|EXECUTE|CREATE|ALTER|DROP|ALL PRIVILEGES)\b/i);
    assert.throws(() => dba('SELECT ar_v1_capture_definitions()', database, user), /denied/i);
    assert.deepEqual(JSON.parse(await output(['status'], { ...env, ZDAS_USER: user })), {captureVerified:true, caughtUp:false});
  }
  assert.equal((await invoke(['backfill'], env)).code, 1); // no seed yet
  const seed = await output(['print-seed'], env);
  assert.throws(() => dba(seed, database, 'ar_worker'), /denied/i);
  dba(seed, database);
  assert.equal((await invoke(['invalidate'], { ...env, ZDAS_USER: 'ar_serve' })).code, 1);
  const cut = await invoke(['backfill', '--batch-size', '16', '--delay-ms', '60000'], env, { interrupt: 'SIGTERM' });
  assert.equal(cut.code, 143, JSON.stringify(cut));
  const t0 = performance.now();
  const resumed = (await output(['backfill','--batch-size','16','--delay-ms','25'], env)).trim().split('\n').map(x => JSON.parse(x));
  const resumeMs = performance.now() - t0;
  assert.equal(resumed.reduce((s,r) => s + r.examined, 0), 113); // 128 cards + stale id - 16 committed
  assert.deepEqual(await status(), { captureVerified: true, caughtUp: true });
  assert.deepEqual(JSON.parse(await output(['status'], { ...env, DATABASE_MODE: 'zdas' })), await status());
  assert.equal((await db.query('SELECT * FROM approval_ready_index WHERE card_id=999')).length, 0);
  assert.deepEqual(await db.query('SELECT origin_bot_id, resolved_at FROM approval_ready_index WHERE card_id=1'), [{origin_bot_id:'bot:owner', resolved_at:null}]);
  for (const bot of ['bot', 'other', 'nobody', undefined]) {
    const rows = await baseline(bot);
    assert.deepEqual(await shadow(50, bot), rows);
    assert.deepEqual(await ready(50, bot), rows);
    assert.deepEqual(events.splice(0), ['shadowMatch', rows.length ? 'indexed' : 'empty']);
  }
  const repo = new ApprovalCardRepository(db);
  const consumed = before[0].id;
  assert.equal(await repo.markProcessed(consumed, true), true);
  assert.ok(!ids(await ready(50, 'bot')).includes(consumed));
  // Old writer directly changes parent or inserts a card; trigger must maintain
  // the replica without that writer or the poller running repair logic.
  dba("UPDATE flow_runs SET completed_at=0 WHERE flow_id='a'", database);
  assert.deepEqual(await ready(50, 'bot'), await baseline('bot'));
  dba("UPDATE flow_runs SET completed_at=NULL, origin_bot_id='moved' WHERE flow_id='a'", database);
  dba("INSERT INTO approval_cards(id,flow_id,status,delivery_mode,resolved_at) VALUES (130,'a','rejected','card-web',140)", database);
  assert.deepEqual(await ready(50, 'moved'), await baseline('moved'));
  assert.equal((await ready(50,'moved'))[0].id, 130);
  assert.ok(!events.splice(0).includes('fallback'));
  dba('ANALYZE TABLE approval_cards,flow_runs,approval_ready_index', database);
  observed.length = 0;
  const measure = async fn => { const start = performance.now(); for (let i=0; i<20; ++i) await fn(); return +(performance.now()-start).toFixed(2); };
  const baselineMs = await measure(() => baseline('bot'));
  const readyMs = await measure(() => ready(50,'bot'));
  const plans = {};
  for (const [tag, regex] of [['page', /FROM approval_ready_index i/], ['details', /AS timeKey\s+FROM approval_cards ac/], ['parent', /SELECT \? AS flow_id FROM flow_runs fr WHERE fr\.flow_id = \?/]]) {
    const query = observed.find(([sql]) => regex.test(sql)); assert.ok(query, `missing ${tag} on ready path`);
    plans[tag] = (await db.query(`EXPLAIN ${query[0]}`, query[1])).map(({table,type,key,rows,Extra}) => ({table,type,key,rows,Extra}));
  }
  t.diagnostic(JSON.stringify({ version, fixtureRows:history.length, resumedBatches:resumed.length, resumeMs:+resumeMs.toFixed(2),
    sequentialPolls:20, baselineMs, readyMs, verifierPlan, plans }));
  // Fault injection only on this disposable database: leave the completed
  // marker in place to prove both consumers recheck live evidence every time.
  async function refusesReady(signal) {
    await rejectsReady(signal, 'moved');
    assert.equal((await invoke(['backfill'], env)).code, 1);
  }
  dba("REVOKE SELECT ON ar_v1_capture_catalog FROM 'ar_serve'@'localhost', 'ar_worker'@'localhost'", database);
  await refusesReady('error');
  assert.equal((await invoke(['status'], env)).code, 1);
  dba("GRANT SELECT ON ar_v1_capture_catalog TO 'ar_serve'@'localhost', 'ar_worker'@'localhost'", database);
  // A mistakenly restored table with the exact previous evidence is not a
  // live verifier. Do not trust it even if the old SELECT grant still works.
  dba('CREATE TABLE saved_catalog AS SELECT * FROM ar_v1_capture_catalog', database);
  dba('RENAME TABLE ar_v1_capture_catalog TO held_view, saved_catalog TO ar_v1_capture_catalog', database);
  assert.deepEqual(await status(), {captureVerified:false,caughtUp:false});
  await refusesReady('notReady');
  dba('RENAME TABLE ar_v1_capture_catalog TO saved_catalog, held_view TO ar_v1_capture_catalog', database);
  // All valid definitions with a different generation: evidence is real but
  // not continuous with this marker. A partial set must not verify either.
  const fresh = (await output(['print-ddl', 'mysql'])).split('$$');
  const triggers = fresh.filter(s => s.trimStart().startsWith('CREATE TRIGGER '));
  assert.equal(triggers.length, 6);
  for (const trigger of triggers) dba(`DROP TRIGGER ${trigger.match(/CREATE TRIGGER (\w+)/)[1]}`, database);
  assert.deepEqual(await status(), {captureVerified:false,caughtUp:false});
  await refusesReady('notReady');
  dba(`DELIMITER $$\n${triggers.join('$$')}$$\nDELIMITER ;`, database);
  assert.deepEqual(await status(), {captureVerified:true,caughtUp:false});
  await refusesReady('notReady');
  await output(['invalidate'], env);
  assert.deepEqual(await status(), {captureVerified:true,caughtUp:false});
  await rejectsReady('notReady', 'bot');
  await rejectsReady('notReady', undefined);
  assert.equal((await invoke(['backfill'], env)).code, 1);
  assert.deepEqual(await db.query('SELECT id FROM schema_version'), [{id:55}]);
});
