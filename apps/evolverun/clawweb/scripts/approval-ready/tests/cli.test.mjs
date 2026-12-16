import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import Database from 'better-sqlite3';
import { mysqlOptions } from '../connection.mjs';
import { invoke, output } from './helpers.mjs';

test('startup, argument redaction, and offline SQL with a fresh generation per installation', async () => {
  const help = await output(['--help']);
  assert.match(help, /print-ddl/); assert.match(help, /turn off the global approval polling switch/);
  const sentinel = randomUUID();
  for (const [args, diagnostic] of [
    [['status', sentinel], /Invalid command or arguments/],
    [['backfill', '--password', sentinel], /Invalid backfill options/],
    [['backfill', '--password=example'], /Invalid backfill options/],
    [['backfill', '--batch-size', sentinel], /Batch size must be/],
    [['backfill', '--delay-ms', '0'], /Delay must be/],
    [['install'], /Invalid command or arguments/],
    [['drop'], /Invalid command or arguments/],
  ]) {
    const result = await invoke(args);
    assert.equal(result.code, 1); assert.equal(result.out, '');
    assert.match(result.err, diagnostic);
    assert.ok(!result.err.includes('--password') && !result.err.includes('example'));
    assert.ok(!result.err.includes(sentinel), 'stderr must not echo argument values');
  }
  for (const mode of ['sqlite', 'mysql', 'zdas']) {
    const ddl = await output(['print-ddl', mode]);
    assert.equal((ddl.match(/CREATE TRIGGER/g) ?? []).length, 6);
    assert.doesNotMatch(ddl, /CREATE TABLE|DROP TRIGGER|INSERT INTO schema_version/i);
    assert.equal(ddl.includes('DELIMITER $$'), mode !== 'sqlite');
    assert.equal((ddl.match(/SQL SECURITY DEFINER/g) ?? []).length, mode === 'sqlite' ? 0 : 2);
    assert.doesNotMatch(ddl, /\b(?:PREPARE|GRANT)\b/i);
    const stamps = ddl.match(/approval-ready\/v1:[0-9a-f]{32}/g);
    assert.equal(stamps?.length, 6); assert.equal(new Set(stamps).size, 1);
    assert.ok(!(await output(['print-ddl', mode])).includes(stamps[0]));
  }
});

test('TCP always verifies TLS chain, hostname and version; socket cannot silently override a host', () => {
  const config = { ZDAS_HOST: 'fixture.example.invalid', ZDAS_PORT: '3306', ZDAS_DATABASE: 'test', ZDAS_USER: 'test', ZDAS_PASSWORD: 'example' };
  const opts = mysqlOptions(config);
  assert.equal(opts.password, config.ZDAS_PASSWORD);
  assert.deepEqual(opts.ssl, { minVersion: 'TLSv1.2', rejectUnauthorized: true, verifyIdentity: true });
  for (const patch of [{ ZDAS_HOST: '127.0.0.1' }, { ZDAS_HOST: '::1' }, { ZDAS_HOST: '' }, { ZDAS_PORT: '1xyz' },
    { ZDAS_PORT: '0' }, { ZDAS_PORT: '65536' }, { ZDAS_SOCKET: '/a/socket' }]) assert.throws(() => mysqlOptions({ ...config, ...patch }));
  assert.equal(mysqlOptions({ ZDAS_USER: 'test', ZDAS_DATABASE: 'test', ZDAS_SOCKET: '/a/socket' }).socketPath, '/a/socket');
});

test('SQLite: no database creation or migration, DBA-only installation and seed, restart from committed progress', async t => {
  const root = mkdtempSync(join(tmpdir(), 'ready-cli-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const sentinel = randomUUID();
  const file = join(root, `${sentinel}.sqlite`);
  const env = { DATABASE_MODE: 'sqlite', SQLITE_PATH: file };
  const missing = await invoke(['status'], env);
  assert.equal(missing.code, 1); assert.equal(missing.out, '');
  assert.match(missing.err, /Approval-ready command failed/);
  assert.ok(!missing.err.includes(sentinel), 'stderr must not echo the SQLite filename');
  assert.ok(!existsSync(file));
  const db = new Database(file); t.after(() => db.close());
  assert.equal((await invoke(['backfill'], env)).code, 1);
  assert.deepEqual(db.prepare('SELECT name FROM sqlite_master').all(), []);
  db.exec(`CREATE TABLE schema_version(id INTEGER PRIMARY KEY, version INTEGER, description TEXT);
    INSERT INTO schema_version VALUES (55, 55, 'unrelated migration');
    CREATE TABLE approval_ready_index(card_id INTEGER PRIMARY KEY, origin_bot_id TEXT, resolved_at INTEGER) STRICT;
    CREATE TABLE flow_runs(flow_id TEXT PRIMARY KEY, origin_bot_id TEXT, status TEXT, completed_at INTEGER);
    CREATE TABLE approval_cards(id INTEGER PRIMARY KEY, flow_id TEXT, status TEXT, delivery_mode TEXT, resolved_at INTEGER, processed_at INTEGER) STRICT;
    INSERT INTO flow_runs VALUES ('run', 'a', NULL, NULL);
    INSERT INTO approval_cards VALUES (1,'run','approved','card-web',1,NULL),(2,'run','rejected','card-web',3,NULL),
      (3,'run','pending','card-web',NULL,NULL); INSERT INTO approval_ready_index VALUES (9,'stale',9);`);
  const status = () => output(['status'], env).then(JSON.parse);
  assert.deepEqual(await status(), { captureVerified: false, caughtUp: false });
  assert.equal((await invoke(['print-seed'], env)).code, 1);
  const ddl = await output(['print-ddl', 'sqlite']); db.exec(ddl);
  const seed = await output(['print-seed'], env);
  assert.equal((await invoke(['backfill'], env)).code, 1); // print-seed did not apply itself.
  db.exec(seed);
  const partial = await invoke(['backfill', '--batch-size', '1', '--delay-ms', '60000'], env, { interrupt: 'SIGINT' });
  assert.equal(partial.code, 130, JSON.stringify(partial));
  assert.match(partial.out, /"interrupted":true/);
  assert.deepEqual(await status(), { captureVerified: true, caughtUp: false });
  const progress = (await output(['backfill', '--batch-size', '1', '--delay-ms', '25'], env)).trim().split('\n').map(s => JSON.parse(s));
  assert.equal(progress.reduce((n, x) => n + x.examined, 0), 3); // first batch removed stale id 9.
  assert.equal(progress.at(-1).caughtUp, true);
  assert.deepEqual(await status(), { captureVerified: true, caughtUp: true });
  assert.deepEqual(db.prepare('SELECT card_id FROM approval_ready_index ORDER BY card_id').all(), [{ card_id: 1 }, { card_id: 2 }]);
  assert.equal(JSON.parse(await output(['backfill'], env)).examined, 0);
  await output(['invalidate'], env); await output(['invalidate'], env);
  assert.deepEqual(await status(), { captureVerified: true, caughtUp: false });
  assert.deepEqual(db.prepare('SELECT id FROM schema_version').all(), [{ id: 55 }]);
  assert.equal(db.prepare("SELECT COUNT(*) n FROM sqlite_master WHERE type='trigger'").get().n, 6);
});
