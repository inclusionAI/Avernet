import assert from 'node:assert/strict';
import test from 'node:test';
import mysql from 'mysql2/promise';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { ApprovalPollUnavailable, createReadyPoller } from '@avernet/workflow/server/services/approval-ready-polling';
import { readApprovalBaseline } from '@avernet/workflow/server/repositories/approval-ready-read';
import { ApprovalCardRepository } from '@avernet/workflow/server/repositories/approval-card-repository';
import { FlowRunRepository } from '@avernet/workflow/server/repositories/flow-run-repository';
import { invoke, scan } from './helpers.mjs';
import { startMysql57 } from './mysql57-daemon.mjs';

test('MySQL 5.7: offline repair, read-only comparison, polling and transactional application writes', async t => {
  const { dba, socket, version } = await startMysql57(t);
  const database = 'approval_fixture';
  dba(`CREATE DATABASE ${database} CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci`);
  const pool = mysql.createPool({ user: 'ar_serve', socketPath: socket, database, connectionLimit: 2 });
  const db = new MysqlDatabase(pool, 'mysql');
  t.after(() => db.close());
  const env = { DATABASE_MODE: 'mysql', ZDAS_SOCKET: socket, ZDAS_USER: 'ar_worker', ZDAS_DATABASE: database };
  const reader = { ...env, ZDAS_USER: 'ar_check' };
  const check = ['check', '--delay-ms', '25'];
  const backfill = ['backfill', '--batch-size', '16', '--delay-ms', '25'];

  // The first batch checks the actual column types, unique keys and collations.
  // Both flow IDs and both owner columns inherit the same database collation.
  dba(`CREATE TABLE flow_runs(flow_id VARCHAR(80) PRIMARY KEY, origin_bot_id VARCHAR(80), status VARCHAR(32), completed_at BIGINT,
      retry_epoch INT NOT NULL DEFAULT 0, result_json TEXT, gmt_modified DATETIME) ENGINE=InnoDB;
    CREATE TABLE approval_cards(id BIGINT PRIMARY KEY, flow_id VARCHAR(80), node_id VARCHAR(80), workflow_id VARCHAR(80), workflow_title VARCHAR(80),
      approval_type VARCHAR(32), message TEXT, card_fields_json TEXT, approver_ids TEXT, approver_names TEXT, approval_policy TEXT,
      approved_by TEXT, rejected_by TEXT, status VARCHAR(32), delivery_mode VARCHAR(32), created_at BIGINT, resolved_at BIGINT,
      comment TEXT, gmt_create BIGINT, gmt_modified BIGINT, processed_at BIGINT, KEY(flow_id,node_id)) ENGINE=InnoDB;
    CREATE TABLE approval_ready_index(card_id BIGINT PRIMARY KEY, origin_bot_id VARCHAR(80), resolved_at BIGINT,
      KEY ready_time(resolved_at,card_id), KEY ready_owner(origin_bot_id,resolved_at,card_id)) ENGINE=InnoDB;
    CREATE TABLE flow_retry_requests(flow_id VARCHAR(80) PRIMARY KEY, status VARCHAR(32)) ENGINE=InnoDB;
    INSERT INTO flow_runs(flow_id,origin_bot_id,status,completed_at) VALUES
      ('a','bot:owner','running',NULL), ('b','other','running',NULL), ('h',NULL,NULL,NULL), ('c','bot',' COMPLETED ',NULL);
    INSERT INTO approval_ready_index VALUES (999,'stale',1), (1,'obsolete',100);`, database);
  const history = Array.from({ length: 128 }, (_, n) => [n + 1, ['a','b','h','c','missing'][n % 5],
    n % 2 ? 'approved' : 'rejected', 'card-web', n % 7 ? n % 4 : null, n > 11 ? 42 : null]);
  dba(mysql.format('INSERT INTO approval_cards(id,flow_id,status,delivery_mode,resolved_at,processed_at) VALUES ?', [history]), database);
  // The checker has SELECT only. Withhold individual write grants until the
  // corresponding rollback test has proved that a partial change cannot commit.
  dba(`CREATE USER 'ar_check'@'localhost'; CREATE USER 'ar_serve'@'localhost'; CREATE USER 'ar_worker'@'localhost';
    GRANT SELECT ON flow_runs TO 'ar_check'@'localhost', 'ar_serve'@'localhost', 'ar_worker'@'localhost';
    GRANT SELECT ON approval_cards TO 'ar_check'@'localhost', 'ar_serve'@'localhost', 'ar_worker'@'localhost';
    GRANT SELECT ON approval_ready_index TO 'ar_check'@'localhost', 'ar_serve'@'localhost', 'ar_worker'@'localhost';
    GRANT INSERT, DELETE ON approval_ready_index TO 'ar_worker'@'localhost';
    GRANT SELECT ON flow_retry_requests TO 'ar_serve'@'localhost';
    GRANT UPDATE(status,origin_bot_id,gmt_modified) ON flow_runs TO 'ar_serve'@'localhost';
    GRANT UPDATE(approved_by,rejected_by,status,resolved_at,comment,processed_at) ON approval_cards TO 'ar_serve'@'localhost'`, database);

  const index = () => db.query('SELECT card_id, origin_bot_id, resolved_at FROM approval_ready_index ORDER BY card_id');
  const initial = await index();
  assert.deepEqual(await scan(check, reader, { code: 2 }), {
    command: 'check', batches: 3, examined: 129, missing: 7, stale: 1, changed: 1, done: true,
  });
  assert.deepEqual(await index(), initial);
  const denied = await invoke(['backfill', '--batch-size', '200'], env);
  assert.equal(denied.code, 1); assert.equal(denied.out, '');
  assert.doesNotMatch(denied.err, /ar_worker|approval_fixture|obsolete|UPDATE|bot:owner/);
  assert.deepEqual(await index(), initial, 'failed update must roll back inserts and deletes in the batch');
  dba("GRANT UPDATE ON approval_ready_index TO 'ar_worker'@'localhost'", database);
  const cut = await scan(['backfill', '--batch-size', '16', '--delay-ms', '60000'], env, { interrupt: 'SIGTERM', code: 143 });
  assert.equal(cut.examined, 16); assert.equal(cut.stale, 1);
  assert.deepEqual(await index(), [{ card_id: 1, origin_bot_id: 'obsolete', resolved_at: 100 }]);
  const t0 = performance.now();
  const repaired = await scan(backfill, env);
  const repairMs = performance.now() - t0;
  // All 128 cards are revisited, including the 15 already examined before interruption.
  assert.deepEqual(repaired, { command: 'backfill', batches: 8, examined: 128, missing: 7, stale: 0, changed: 1, done: true });
  const expected = await index();
  assert.deepEqual(expected.map(r => r.card_id), [1, 2, 3, 6, 7, 8, 11, 12]);
  assert.deepEqual(expected[0], { card_id: 1, origin_bot_id: 'bot:owner', resolved_at: null });
  assert.deepEqual(await scan(backfill, env), { ...repaired, missing: 0, changed: 0 });
  assert.deepEqual(await index(), expected);
  const clean = await scan(check, reader);
  assert.deepEqual(clean, { command: 'check', batches: 3, examined: 128, missing: 0, stale: 0, changed: 0, done: true });
  assert.deepEqual(await scan(check, { ...reader, DATABASE_MODE: 'zdas' }), clean);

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
  for (const bot of ['bot', 'other', 'nobody', undefined]) {
    const rows = await baseline(bot);
    assert.deepEqual(await shadow(50, bot), rows);
    assert.deepEqual(await ready(50, bot), rows);
    assert.deepEqual(events.splice(0), ['shadowMatch', rows.length ? 'indexed' : 'empty']);
  }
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
  t.diagnostic(JSON.stringify({ version, fixtureRows: history.length, batches: repaired.batches, repairMs: +repairMs.toFixed(2),
    sequentialPolls: 20, baselineMs, readyMs, plans }));

  // Exercise application transactions, not raw SQL that pretends to maintain the index.
  dba(`INSERT INTO approval_cards(id,flow_id,node_id,status,delivery_mode,approver_ids,approval_policy,approved_by,rejected_by)
    VALUES (130,'a','approval','pending','card-web','voter','any','','')`, database);
  const cards = new ApprovalCardRepository(db);
  const runs = new FlowRunRepository(db);
  const vote = () => cards.recordAction(130, 'voter', 'approve');
  await assert.rejects(vote(), { code: 'ER_TABLEACCESS_DENIED_ERROR' });
  const pending = await cards.findById(130);
  assert.equal(pending.status, 'pending'); assert.equal(pending.approved_by, ''); assert.equal(pending.resolved_at, null);
  assert.deepEqual(await index(), expected);
  dba("GRANT INSERT, UPDATE ON approval_ready_index TO 'ar_serve'@'localhost'", database);
  assert.equal((await vote()).status, 'approved');
  const approved = await cards.findById(130);
  assert.ok(approved.resolved_at > 0);
  assert.deepEqual((await index()).at(-1), { card_id: 130, origin_bot_id: 'bot:owner', resolved_at: approved.resolved_at });
  assert.equal((await ready(50, 'bot'))[0].id, 130);
  assert.equal(await runs.updateSessionInfo('a', { originBotId: 'moved' }), true);
  assert.deepEqual(await ready(50, 'bot'), await baseline('bot'));
  assert.deepEqual(await ready(50, 'moved'), await baseline('moved'));
  assert.equal((await ready(50, 'moved'))[0].id, 130);

  assert.equal(await cards.markProcessed(130), true);
  assert.equal((await cards.findById(130)).processed_at, null);
  await assert.rejects(cards.markProcessed(130, true), { code: 'ER_TABLEACCESS_DENIED_ERROR' });
  assert.equal((await cards.findById(130)).processed_at, null);
  assert.equal((await ready(50, 'moved'))[0].id, 130);
  dba("GRANT DELETE ON approval_ready_index TO 'ar_serve'@'localhost'", database);
  assert.equal(await cards.markProcessed(130, true), true);
  assert.ok((await cards.findById(130)).processed_at > 0);
  assert.ok(!(await index()).some(row => row.card_id === 130));
  assert.deepEqual(await ready(50, 'moved'), await baseline('moved'));
  assert.equal(await runs.updateStatus('a', 'cancelled'), true);
  assert.deepEqual((await index()).map(row => row.card_id), [2, 3, 7, 8, 12]);
  assert.deepEqual(await scan(check, reader), { ...clean, examined: 129 });

  // A real read failure must not silently fall back to the baseline or return empty.
  dba('RENAME TABLE approval_ready_index TO unavailable_index', database);
  events.length = 0; observed.length = 0;
  await assert.rejects(ready(50, 'other'), ApprovalPollUnavailable);
  assert.deepEqual(events, ['error']);
  assert.ok(!observed.some(([sql]) => /FROM approval_cards ac\s+WHERE[\s\S]+AND EXISTS/.test(sql)));
  assert.equal((await invoke(check, reader)).code, 1);
});
