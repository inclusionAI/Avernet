import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import test from 'node:test';
import Database from 'better-sqlite3';
import { mysqlOptions } from '../connection.mjs';
import { invoke, output, scan } from './helpers.mjs';

test('help and argument validation need no database and never echo input', async () => {
  const help = await output(['--help']);
  assert.match(help, /backfill/); assert.match(help, /check/); assert.match(help, /default 50/);
  const sentinel = randomUUID();
  for (const [args, diagnostic] of [
    [['print-ddl', 'mysql'], /Invalid command/], [['print-seed'], /Invalid command/],
    [['invalidate'], /Invalid command/], [['status'], /Invalid command/],
    [['install'], /Invalid command/], [['drop'], /Invalid command/],
    [[sentinel], /Invalid command/], [['check', sentinel], /Invalid options/],
    [['backfill', '--password', sentinel], /Invalid options/],
    [['check', '--password=dummy'], /Invalid options/],
    [['check', '--apply'], /Invalid options/],
    [['backfill', '--batch-size', sentinel], /Batch size must be/],
    [['check', '--batch-size', '0'], /Batch size must be/],
    [['backfill', '--batch-size', '201'], /Batch size must be/],
    [['backfill', '--delay-ms', '24'], /Delay must be/],
    [['check', '--delay-ms', '60001'], /Delay must be/],
    [['check'], /Explicit DATABASE_MODE/],
  ]) {
    const result = await invoke(args);
    assert.equal(result.code, 1); assert.equal(result.out, '');
    assert.match(result.err, diagnostic);
    assert.ok(!result.err.includes('--password') && !result.err.includes('dummy') && !result.err.includes(sentinel));
  }
});

test('TCP always verifies TLS chain, hostname and version; socket cannot silently override a host', () => {
  const config = { ZDAS_HOST: 'fixture.example.invalid', ZDAS_PORT: '3306', ZDAS_DATABASE: 'test', ZDAS_USER: 'test', ZDAS_PASSWORD: 'example' };
  const opts = mysqlOptions(config);
  assert.equal(opts.password, config.ZDAS_PASSWORD);
  assert.deepEqual(opts.ssl, { minVersion: 'TLSv1.2', rejectUnauthorized: true, verifyIdentity: true });
  assert.equal(opts.multipleStatements, false);
  for (const patch of [{ ZDAS_HOST: '127.0.0.1' }, { ZDAS_HOST: '::1' }, { ZDAS_HOST: '' }, { ZDAS_PORT: '1xyz' },
    { ZDAS_PORT: '0' }, { ZDAS_PORT: '65536' }, { ZDAS_SOCKET: '/a/socket' }, { ZDAS_USER: '' }, { ZDAS_DATABASE: '' }]) {
    assert.throws(() => mysqlOptions({ ...config, ...patch }));
  }
  const local = { ZDAS_USER: 'test', ZDAS_DATABASE: 'test' };
  assert.throws(() => mysqlOptions({ ...local, ZDAS_SOCKET: 'relative' }));
  assert.equal(mysqlOptions({ ...local, ZDAS_SOCKET: '/a/socket' }).socketPath, '/a/socket');
});

function sqliteEnv(t) {
  const root = mkdtempSync(join(tmpdir(), 'ready-cli-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  return { DATABASE_MODE: 'sqlite', SQLITE_PATH: join(root, `${randomUUID()}.sqlite`) };
}

test('SQLite: neither command creates a database or tables, or reveals a path on failure', async t => {
  const env = sqliteEnv(t);
  for (const command of ['check', 'backfill']) {
    const missing = await invoke([command], env);
    assert.equal(missing.code, 1); assert.equal(missing.out, '');
    assert.match(missing.err, /Approval-ready command failed/);
    assert.ok(!missing.err.includes(basename(env.SQLITE_PATH, '.sqlite')));
    assert.ok(!existsSync(env.SQLITE_PATH));
  }
  const db = new Database(env.SQLITE_PATH); t.after(() => db.close());
  for (const command of ['check', 'backfill']) {
    assert.equal((await invoke([command], env)).code, 1);
    assert.deepEqual(db.prepare('SELECT name FROM sqlite_master').all(), []);
  }
});

function fixture(t) {
  const env = sqliteEnv(t);
  const db = new Database(env.SQLITE_PATH); t.after(() => db.close());
  db.exec(`CREATE TABLE flow_runs(flow_id TEXT COLLATE NOCASE PRIMARY KEY, origin_bot_id TEXT, status TEXT, completed_at INTEGER);
    CREATE TABLE approval_cards(id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE, status TEXT, delivery_mode TEXT, resolved_at INTEGER, processed_at INTEGER);
    CREATE TABLE approval_ready_index(card_id INTEGER PRIMARY KEY, origin_bot_id TEXT, resolved_at INTEGER);
    INSERT INTO flow_runs VALUES ('run', 'private-owner', 'running', NULL);`);
  return { db, env };
}

test('SQLite: an empty scan succeeds but incompatible owner collations fail before the first repair', async t => {
  const { db, env } = fixture(t);
  assert.deepEqual(await scan(['check'], env), {
    command: 'check', batches: 1, examined: 0, missing: 0, stale: 0, changed: 0, done: true,
  });
  db.exec(`DROP TABLE approval_ready_index;
    CREATE TABLE approval_ready_index(card_id INTEGER PRIMARY KEY, origin_bot_id TEXT COLLATE NOCASE, resolved_at INTEGER);
    INSERT INTO approval_ready_index VALUES (9,'orphan',9);`);
  for (const command of ['check', 'backfill']) {
    const failure = await invoke([command], env);
    assert.equal(failure.code, 1); assert.equal(failure.out, '');
    assert.deepEqual(db.prepare('SELECT card_id FROM approval_ready_index').all(), [{ card_id: 9 }]);
  }
});

test('SQLite: check reports all differences without writing; interrupted repair restarts at the head', async t => {
  const { db, env } = fixture(t);
  // Adjacent keys beyond Number.MAX_SAFE_INTEGER must survive the page boundary.
  db.exec(`INSERT INTO approval_cards VALUES
    (9007199254740993,'RUN','approved','card-web',1,NULL), (9007199254740992,'run','rejected','card-web',NULL,NULL),
    (3,'run','approved','card-web',2,10), (2,'run','rejected','card-web',3,NULL), (1,'run','pending','card-web',NULL,NULL);
    INSERT INTO approval_ready_index VALUES (9,'orphan',9), (3,'private-owner',2), (2,'wrong',42);`);
  const index = () => db.prepare('SELECT CAST(card_id AS TEXT), origin_bot_id, resolved_at FROM approval_ready_index ORDER BY card_id').raw().all();
  const initial = index();
  const source = () => db.prepare('SELECT * FROM approval_cards ORDER BY id').safeIntegers().all();
  const original = source();
  const options = ['--batch-size', '1', '--delay-ms', '25'];
  const dirty = await invoke(['check', ...options], env);
  assert.equal(dirty.code, 2); assert.equal(dirty.err, '');
  assert.deepEqual(dirty.out.trim().split('\n').map(line => JSON.parse(line)), [
    [1, 0, 0], [2, 0, 0], [2, 1, 0], [2, 2, 0], [2, 2, 1], [2, 2, 1],
  ].map(([missing, stale, changed], i) => ({
    command: 'check', batches: i + 1, examined: i + 1, missing, stale, changed, done: i === 5,
  })));
  assert.deepEqual(index(), initial);
  const partial = await scan(['backfill', '--batch-size', '1', '--delay-ms', '60000'], env, { interrupt: 'SIGINT', code: 130 });
  assert.deepEqual(partial, { command: 'backfill', batches: 1, examined: 1, missing: 1, stale: 0, changed: 0, done: false, interrupted: true });
  assert.deepEqual(index(), [...initial, ['9007199254740993', 'private-owner', 1]]);
  assert.deepEqual(await scan(['backfill', ...options], env), {
    command: 'backfill', batches: 6, examined: 6, missing: 1, stale: 2, changed: 1, done: true,
  });
  const repaired = [['2', 'private-owner', 3], ['9007199254740992', 'private-owner', null], ['9007199254740993', 'private-owner', 1]];
  for (const command of ['backfill', 'check']) {
    assert.deepEqual(await scan([command], env), { command, batches: 1, examined: 5, missing: 0, stale: 0, changed: 0, done: true });
    assert.deepEqual(index(), repaired);
  }
  assert.deepEqual(source(), original);
});

test('SQLite: default 50, interruptible check and nonzero exit for each kind of drift alone', async t => {
  const { db, env } = fixture(t);
  db.exec(`WITH RECURSIVE ids(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM ids WHERE n<51)
    INSERT INTO approval_cards SELECT n,'run','pending','card-web',NULL,NULL FROM ids;
    UPDATE approval_cards SET status='approved' WHERE id=51;`);
  const cut = await scan(['check', '--delay-ms', '60000'], env, { interrupt: 'SIGTERM', code: 143 });
  assert.equal(cut.examined, 50); assert.equal(cut.batches, 1);
  for (const [difference, sql] of [
    ['missing', ''],
    ['changed', "INSERT INTO approval_ready_index VALUES (51,'private-owner',1)"],
    ['stale', "UPDATE approval_cards SET status='pending' WHERE id=51"],
  ]) {
    if (sql) db.exec(sql);
    const summary = await scan(['check', '--delay-ms', '25'], env, { code: 2 });
    assert.deepEqual(summary, { command: 'check', batches: 2, examined: 51, missing: 0, stale: 0, changed: 0, [difference]: 1, done: true });
  }
});
