import { createHash, randomBytes } from 'node:crypto';
import { distributedLockMigrations } from '@avernet/clawweb-shared/server/schema-distributed-lock';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { AppConfigRepository } from '@avernet/clawevolve/server/repositories/app-config-repository';
import { database } from './test-database.js';
import { diagnosisShard, readDiagnosisScope } from '../diagnosis-scope.js';
import { createMonitoringRuntime } from '../monitoring-runtime.js';
import { fixtureIntegration } from './identity-fixtures.js';
import { reconcileDiagnosisScope } from '../diagnosis-sync.js';
import { BotDiagnosisRecoveryConfigRepository } from '../../../repositories/bot-diagnosis-recovery-config-repository.js';

let db: IDatabase;
const runtimeKey = 'diagnosis_scope_runtime';
const trusted = { ...fixtureIntegration,
  scope: { tenant: 'teamclaw', allowedTargetEnvs: ['prod'] }, isolatedStorageTenant: 'teamclaw' };
const bot = { botId: 'demo_04', entityId: '00123', env: 'prod' };
const query = { env: 'prod', shardId: '03', mode: 'full' };
const fetchScope = (args = query) => readDiagnosisScope(db, args);
const current = () => new BotDiagnosisRecoveryConfigRepository(db).find(bot);
const tick = async () => {
  // Advance only the isolated test lease, simulating the next hourly window.
  await db.exec("UPDATE clawweb_distributed_locks SET next_acquire_at_ms=0 WHERE scene='diagnosis-scope'", []);
  return reconcileDiagnosisScope(db, 'pre');
};
beforeEach(async () => {
  db = database(':memory:');
  for (const version of [134, 154, 158]) {
    const m = [...migrations, ...distributedLockMigrations].find(m => m.version === version)!;
    await m.migrate?.(db);
    for (const sql of m.sql) await db.exec(db.dialect.renderDdl(sql));
  }
  await db.exec(`CREATE TABLE ac_bots (id INTEGER PRIMARY KEY,bot_id TEXT, entity_id TEXT, env TEXT, status TEXT,
    owner_id TEXT DEFAULT '001', active_engine TEXT DEFAULT 'openclaw', bot_type TEXT DEFAULT 'personal', is_delete INTEGER DEFAULT 0,
    avernet_tenant TEXT DEFAULT 'teamclaw')`);
  await db.exec("INSERT INTO ac_bots(id,bot_id,entity_id,env,status) VALUES (1,'demo_04','00123','prod','ACTIVE')");
  await new AppConfigRepository(db).create({ config_key: runtimeKey, config_json: '{"enabled":true}' });
  await new AppConfigRepository(db).create({ config_key: 'session_recovery_teams', updated_by: 'test',
    config_json: JSON.stringify({ teams: { default: {}, extra: { high_protection: true } } }) });
});
afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  await db.close();
});

it('polls the live switch without taking a lease while off or resetting the cooldown on re-enable', async () => {
  const app = new AppConfigRepository(db);
  await app.delete(runtimeKey);
  vi.useFakeTimers();
  vi.stubEnv('SERVER_ENV', 'pre');
  vi.stubEnv('DIAGNOSIS_SCOPE_HOURLY', '1');
  const reads = vi.spyOn(db, 'query');
  const scans = () => reads.mock.calls.filter(([sql]) => sql.includes('FROM ac_bots')).length;
  const locks = () => db.query("SELECT * FROM clawweb_distributed_locks WHERE scene='diagnosis-scope'");
  const poll = () => vi.advanceTimersByTimeAsync(60000);
  createMonitoringRuntime(() => db, Date.now, trusted);
  createMonitoringRuntime(() => db, Date.now, trusted);
  await vi.advanceTimersByTimeAsync(0);
  expect(reads.mock.calls.filter(([, params]) => params?.[0] === runtimeKey)).toHaveLength(1);
  await app.create({ config_key: runtimeKey, config_json: '{"enabled":false}' });
  await poll();
  await app.update(runtimeKey, { enabled: 0, config_json: '{"enabled":true}' });
  await poll();
  expect(await locks()).toEqual([]);
  expect(scans()).toBe(0);
  expect(await current()).toBeNull();

  await app.update(runtimeKey, { enabled: 1 });
  await poll();
  expect(await current()).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: false });
  const lease = await locks();
  expect(lease).toHaveLength(1);
  await app.update(runtimeKey, { config_json: '{"enabled":false}' });
  await poll();
  await app.update(runtimeKey, { config_json: '{"enabled":true}' });
  await poll();
  expect(scans()).toBe(1);
  expect(await locks()).toEqual(lease);

  await db.exec("UPDATE clawweb_distributed_locks SET next_acquire_at_ms=0 WHERE scene='diagnosis-scope'");
  await db.exec("UPDATE ac_bots SET status='RELEASED'");
  await app.update(runtimeKey, { config_json: '{"enabled":false}' });
  await poll();
  expect(scans()).toBe(1);
  expect((await current())?.diagnosisEnabled).toBe(true);
  await app.update(runtimeKey, { config_json: '{"enabled":true}' });
  await poll();
  expect(scans()).toBe(2);
  expect((await current())?.diagnosisEnabled).toBe(false);
});

it('skips malformed or unreadable settings and recovers on the next valid poll', async () => {
  vi.useFakeTimers();
  vi.stubEnv('SERVER_ENV', 'pre');
  vi.stubEnv('DIAGNOSIS_SCOPE_HOURLY', '0');
  const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.spyOn(AppConfigRepository.prototype, 'findByKey').mockRejectedValueOnce(new Error('private detail'));
  createMonitoringRuntime(() => db, Date.now, trusted);
  await vi.advanceTimersByTimeAsync(0);
  for (const raw of ['{', 'null', '{}', '[]', 'true', '{"enabled":"true"}', '{"enabled":1}']) {
    await db.exec('UPDATE ce_app_config SET config_json=? WHERE config_key=?', [raw, runtimeKey]);
    await vi.advanceTimersByTimeAsync(60000);
  }
  expect(errors).toHaveBeenCalled();
  expect(JSON.stringify(errors.mock.calls)).not.toContain('private detail');
  expect(await db.query("SELECT * FROM clawweb_distributed_locks WHERE scene='diagnosis-scope'")).toEqual([]);
  expect(await current()).toBeNull();
  await new AppConfigRepository(db).update(runtimeKey, { config_json: '{"enabled":true}' });
  await vi.advanceTimersByTimeAsync(60000);
  expect((await current())?.diagnosisEnabled).toBe(true);
});

it.each(['dev', 'unknown', 'sim'])('does not serve the roster or poll on a %s host', hostEnv => {
  const getDb = vi.fn(() => db);
  vi.stubEnv('SERVER_ENV', hostEnv);
  expect(createMonitoringRuntime(getDb, Date.now, trusted).diagnosisScope).toBeUndefined();
  expect(getDb).not.toHaveBeenCalled();
});

it.each(['pre', 'prod'])('requires isolated TeamClaw storage and production target access on %s', hostEnv => {
  const getDb = vi.fn(() => db);
  vi.stubEnv('SERVER_ENV', hostEnv);
  for (const integration of [
    { ...trusted, isolatedStorageTenant: 'other' },
    { ...trusted, scope: { ...trusted.scope, allowedTargetEnvs: ['pre'] } },
    { ...trusted, scope: { ...trusted.scope, tenant: 'other' }, isolatedStorageTenant: 'other' },
  ]) {
    expect(createMonitoringRuntime(getDb, Date.now, integration).diagnosisScope).toBeUndefined();
  }
  expect(getDb).not.toHaveBeenCalled();
});

it.each([
  ['pre', 'pre'], ['prepub', 'pre'], ['prod', 'prod'], ['gray', 'prod'],
])('only runs on the selected host, mapping %s to %s', async (host, expected) => {
  vi.useFakeTimers();
  vi.stubEnv('SERVER_ENV', host);
  const app = new AppConfigRepository(db);
  const select = (execution_env: string) => app.update(runtimeKey, {
    config_json: JSON.stringify({ enabled: true, execution_env }),
  });
  const locks = () => db.query("SELECT * FROM clawweb_distributed_locks WHERE scene='diagnosis-scope'");
  if (expected === 'pre') await select('prod');
  // For prod and gray, leave execution_env absent to check the pre default.
  const runtime = createMonitoringRuntime(() => db, Date.now, trusted);
  await vi.advanceTimersByTimeAsync(0);
  expect(runtime.diagnosisScope).toBeDefined();
  expect(await locks()).toEqual([]);
  expect(await current()).toBeNull();
  await select(expected);
  await vi.advanceTimersByTimeAsync(60000);
  expect(await current()).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: false });
  expect(await locks()).toEqual([expect.objectContaining({
    environment: 'prod', scene: 'diagnosis-scope', tenant_id: 'teamclaw', resource_key: 'hourly',
  })]);
});

it('rejects invalid execution_env on both hosts without consuming a lease', async () => {
  const app = new AppConfigRepository(db);
  for (const execution_env of [null, '', 'PRE', 'gray', 'dev', true, 1, ['pre'], {}]) {
    await app.update(runtimeKey, { config_json: JSON.stringify({ enabled: true, execution_env }) });
    for (const env of ['pre', 'prod'] as const) {
      expect(await reconcileDiagnosisScope(db, env)).toEqual({ acquired: false });
    }
  }
  expect(await current()).toBeNull();
  expect(await db.query("SELECT * FROM clawweb_distributed_locks WHERE scene='diagnosis-scope'")).toEqual([]);
});

it('shares one production lease and cooldown across a live change from pre to prod', async () => {
  const reads = vi.spyOn(db, 'query');
  const scans = () => reads.mock.calls.filter(([sql]) => sql.includes('FROM ac_bots')).length;
  const compete = () => Promise.all([reconcileDiagnosisScope(db, 'pre'), reconcileDiagnosisScope(db, 'prod')]);
  const locks = () => db.query("SELECT * FROM clawweb_distributed_locks WHERE scene='diagnosis-scope'");
  expect((await compete()).map(r => r.acquired)).toEqual([true, false]);
  const lease = await locks();
  expect(lease).toHaveLength(1);
  await new AppConfigRepository(db).update(runtimeKey, { config_json: '{"enabled":true,"execution_env":"prod"}' });
  await db.exec("UPDATE ac_bots SET status='RELEASED'");
  expect((await compete()).map(r => r.acquired)).toEqual([false, false]);
  expect(scans()).toBe(1);
  expect(await locks()).toEqual(lease);
  expect((await current())?.diagnosisEnabled).toBe(true);
  await db.exec("UPDATE clawweb_distributed_locks SET next_acquire_at_ms=0 WHERE scene='diagnosis-scope'");
  expect((await compete()).map(r => r.acquired)).toEqual([false, true]);
  expect(scans()).toBe(2);
  expect((await current())?.diagnosisEnabled).toBe(false);
  expect(await locks()).toHaveLength(1);
});

it('one scan across two hosts, stable versions, deleted ACTIVE dominates and recovery stays off', async () => {
  const spy = vi.spyOn(db, 'query');
  await Promise.all([reconcileDiagnosisScope(db, 'pre'), reconcileDiagnosisScope(db, 'pre')]);
  await reconcileDiagnosisScope(db, 'pre');
  expect(spy.mock.calls.filter(([sql]) => sql.includes('FROM ac_bots'))).toHaveLength(1);
  expect(await current()).toMatchObject({ version: 1, diagnosisEnabled: true, recoveryEnabled: false });
  await tick(); expect((await current())?.version).toBe(1);
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET recovery_enabled=1');
  await db.exec('UPDATE ac_bots SET is_delete=1'); await tick(); await tick();
  expect(await current()).toMatchObject({ version: 2, diagnosisEnabled: false, recoveryEnabled: false });
  await db.exec('UPDATE ac_bots SET is_delete=0'); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: false });
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET diagnosis_enabled=0');
  await db.exec("UPDATE ac_bots SET status='RECYCLED'"); await tick();
  await db.exec("UPDATE ac_bots SET status='ACTIVE'"); await tick(); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: false });
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET diagnosis_enabled=1,recovery_enabled=1'); await tick();
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET diagnosis_enabled=0'); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: true });
});

it.each(['RECYCLED', 'RELEASED'])('preserves the recovery choice across %s and reactivation', async status => {
  await db.exec('UPDATE ac_bots SET status=?', [status]);
  await tick(); expect(await current()).toBeNull();
  await db.exec("UPDATE ac_bots SET status='ACTIVE'"); await tick();
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET recovery_enabled=1');
  const configJson = (await current())!.configJson;
  await db.exec('UPDATE ac_bots SET status=?', [status]); await tick(); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true, configJson, version: 2 });
  expect((await fetchScope()).items).toEqual([]);
  await db.exec("UPDATE ac_bots SET status='REACTIVATING'"); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true, version: 2 });
  await db.exec("UPDATE ac_bots SET status='ACTIVE'"); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: true, configJson, version: 3 });
  expect((await fetchScope()).count).toBe(1);
  await db.exec('UPDATE ac_bots SET status=?,is_delete=1', [status]); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: false, version: 4 });
});

it('honors a recovery opt-out made while a Bot is recycled', async () => {
  await tick();
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET recovery_enabled=1');
  await db.exec("UPDATE ac_bots SET status='RECYCLED'"); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true });
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET recovery_enabled=0');
  await db.exec("UPDATE ac_bots SET status='ACTIVE'"); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: false });
});

it('preserves unknown fields, refreshes teams and engines and reports missing identities without inferring a closure', async () => {
  await tick(); const old = JSON.parse((await current())!.configJson);
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json=?', [JSON.stringify({ ...old, team_key: 'extra', future: 0 })]);
  await db.exec("UPDATE ac_bots SET active_engine='teclaw',bot_type='personal'"); await tick();
  expect(JSON.parse((await current())!.configJson)).toEqual({ ...old, future: 0, team_key: 'extra', high_protection: true, active_engine: 'teclaw', bot_type: 'personal' });
  await db.exec("UPDATE ac_bots SET status='UNKNOWN'"); await tick(); expect((await current())?.diagnosisEnabled).toBe(true);
  await db.exec("UPDATE ac_bots SET status='ACTIVE', entity_id='123'");
  expect(await tick()).toMatchObject({ acquired: true, value: { missing: 1 } });
  expect((await current())?.diagnosisEnabled).toBe(true);
  expect((await new BotDiagnosisRecoveryConfigRepository(db).find({ ...bot, entityId: '123' }))?.diagnosisEnabled).toBe(true);
});

it('does not enroll legacy allowlist entries or ambiguous source keys', async () => {
  await new AppConfigRepository(db).create({ config_key: 'session_recovery_allowlist', updated_by: 'test',
    config_json: JSON.stringify({ allowed_bots: [{ bot_id: bot.botId, entity_id: bot.entityId, env: 'prod' }] }) });
  await tick(); expect(await current()).toBeNull();
  await db.exec('DELETE FROM ce_app_config WHERE config_key<>?', [runtimeKey]);
  await db.exec("INSERT INTO ac_bots(id,bot_id,entity_id,env,status) VALUES (2,'demo_04','00123','prod','ACTIVE')");
  await tick(); expect(await current()).toBeNull();
});

it('selects one shard and includes disabled rows in the overlap without parsing their JSON', async () => {
  expect(diagnosisShard('demo_04','00123')).toBe('03'); expect(diagnosisShard('demo_08','00123')).toBe('07');
  await expect(fetchScope({ ...query, shardId: '11' })).rejects.toMatchObject({ code: 'INVALID_EVENT' });
  await tick(); const full = await fetchScope();
  expect(full.items).toEqual([expect.objectContaining({ engine: 'OC', entity_id: '00123', high_protection: false })]);
  await db.exec("UPDATE ce_bot_diagnosis_recovery_config SET diagnosis_enabled=0,config_json='bad',gmt_modified=?", [Date.parse(full.nextSince)/1000-1]);
  const delta = { ...query, mode: 'delta', since: full.nextSince };
  expect((await fetchScope(delta)).items).toEqual([expect.objectContaining({ diagnosis_enabled: 0 })]);
  expect((await fetchScope()).count).toBe(0);
});

it('rolls back the batch and keeps the one-hour cooldown even on failure', async () => {
  await db.exec("INSERT INTO ac_bots(id,bot_id,entity_id,env,status) VALUES (2,'demo_08','00123','prod','ACTIVE')");
  await db.exec(`CREATE TRIGGER reject_second BEFORE INSERT ON ce_bot_diagnosis_recovery_config
    WHEN NEW.bot_id='demo_08' BEGIN SELECT RAISE(ABORT,'fault'); END`);
  await expect(reconcileDiagnosisScope(db, 'pre')).rejects.toThrow('fault');
  expect(await current()).toBeNull();
  await db.exec('DROP TRIGGER reject_second');
  expect(await reconcileDiagnosisScope(db, 'pre')).toEqual({ acquired: false });
  const [cooldown] = await db.query<{ remaining: number }>(`SELECT next_acquire_at_ms - ${db.dialect.nowMsSql} AS remaining
    FROM clawweb_distributed_locks WHERE scene='diagnosis-scope'`);
  expect(cooldown.remaining).toBeGreaterThan(3590000);
  await tick(); expect((await current())?.version).toBe(1);
});

it.each(['pre', 'prod', 'gray'])('checks the live shared digest on %s independently of the worker', async host => {
  const { createInsightRouter } = await import('../../../routes/insight.js');
  const { default: express } = await import('express');
  vi.stubEnv('SERVER_ENV', host);
  await tick();
  const app = new AppConfigRepository(db);
  await app.delete(runtimeKey);
  vi.useFakeTimers();
  const runtime = createMonitoringRuntime(() => db, Date.now, trusted);
  await vi.advanceTimersByTimeAsync(0);
  vi.useRealTimers();
  const key = 'diagnosis_scope_auth';
  const first = randomBytes(32).toString('hex');
  const second = randomBytes(32).toString('hex');
  const config = (value: string) => JSON.stringify({ token_sha256: createHash('sha256').update(value).digest('hex') });
  const server = express().use('/api/insight/v1', createInsightRouter(null, { monitoring: runtime })).listen(0, '127.0.0.1');
  try {
    await new Promise<void>(resolve => server.once('listening', resolve));
    const base = `http://127.0.0.1:${(server.address() as {port: number}).port}/api/insight/v1/internal/monitoring/diagnosis-scope`;
    const path = '?mode=full&env=prod&shardId=03';
    const get = (value: string, query = path) => fetch(base + query, { headers: { Authorization: `Bearer ${value}` } });
    const reads = vi.spyOn(db, 'transaction');
    expect((await fetch(base + path)).status).toBe(401);
    expect((await get(first)).status).toBe(503);
    await app.create({ config_key: key, config_json: config(first) });
    expect((await fetch(base + path, { headers: { Authorization: `Basic ${first}` } })).status).toBe(401);
    expect((await fetch(base + path + '&token=' + first)).status).toBe(401);
    const denied = await get(second);
    expect(denied.status).toBe(401);
    expect(denied.headers.get('Cache-Control')).toBe('no-store');
    expect(await denied.text()).not.toContain(second);
    expect(reads).not.toHaveBeenCalled();
    expect((await get(first, path.replace('03', '11'))).status).toBe(400);
    expect((await get(first, path.replace('prod', 'pre'))).status).toBe(400);
    expect((await get(first, path + '&since=bad')).status).toBe(400);
    const response = await get(first);
    expect(response.status).toBe(200);
    expect(response.headers.get('Cache-Control')).toBe('no-store');
    const full = await response.json();
    expect(full).toMatchObject({ count: 1, shardId: '03' });
    expect((await get(first, path.replace('03', '07'))).status).toBe(200);
    const delta = path.replace('full', 'delta') + '&since=' + encodeURIComponent(full.nextSince);
    await app.update(key, { config_json: config(second) });
    expect((await get(first, delta)).status).toBe(401);
    expect((await get(second, delta)).status).toBe(200);
    await app.update(key, { enabled: 0 });
    expect((await get(second)).status).toBe(503);
    for (const raw of ['{}', 'null', '{', JSON.stringify({ token_sha256: 'z'.repeat(64) })]) {
      await db.exec('UPDATE ce_app_config SET enabled=1,config_json=? WHERE config_key=?', [raw, key]);
      expect((await get(second)).status).toBe(503);
    }
    await db.exec('DROP TABLE ce_app_config');
    expect((await get(second)).status).toBe(503);
  } finally { server.close(); }
});

it('partitions 40k rows exactly once, reads only changes, fails a partial detail read', async () => {
  await db.exec(`WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM seq WHERE n<40000)
    INSERT INTO ce_bot_diagnosis_recovery_config(bot_id,entity_id,env,diagnosis_enabled,config_json,gmt_modified)
    SELECT 'default',CAST(n AS TEXT),'prod',1,'{"active_engine":"teclaw","bot_type":"personal","high_protection":false,"team_key":"default"}',1 FROM seq`);
  const union = new Set<string>();
  const started = performance.now();
  for (let n=1; n<=10; n++) {
    const shardId = String(n).padStart(2,'0');
    const result = await readDiagnosisScope(db, { ...query, shardId });
    const prior = union.size;
    for (const item of result.items) union.add(item.id);
    expect(union.size).toBe(prior + result.count);
  }
  expect(union.size).toBe(40000);
  const delta = { ...query, mode: 'delta', since: new Date(Date.now()-30000).toISOString().replace(/\.\d+Z$/,'Z') };
  const fullMs = performance.now()-started;
  const timed = async () => {
    const start = performance.now(); const result = await fetchScope(delta);
    return { count: result.count, ms: Math.round(performance.now()-start) };
  };
  const empty = await timed(); expect(empty.count).toBe(0);
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET gmt_modified=unixepoch()-5 WHERE id<=100');
  const sparse = await timed(); expect(sparse.count).toBeGreaterThan(0);
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET gmt_modified=unixepoch()-5');
  const all = await timed(); expect(all.count).toBeGreaterThan(100);
  console.info('sqlite scope test', { fullMs: Math.round(fullMs), empty, sparse, all });
  const original = db.query.bind(db); let batches = 0;
  vi.spyOn(db, 'transaction').mockImplementation(async work => work({ ...db, query: async (sql, params) => {
    if (sql.includes('WHERE id IN') && ++batches === 2) throw new Error('detail fault');
    return original(sql, params);
  }} as IDatabase));
  await expect(fetchScope(delta)).rejects.toThrow('detail fault');
}, 30000);

it('recomputes a conflicting batch using the newly committed administrator version', async () => {
  await tick();
  await db.exec("UPDATE ac_bots SET active_engine='teclaw'");
  const { MonitoringError } = await import('../contracts.js');
  const original = db.transaction.bind(db);
  const conflict = vi.spyOn(BotDiagnosisRecoveryConfigRepository.prototype, 'replaceConfiguration')
    .mockRejectedValueOnce(new MonitoringError('EVENT_CONFLICT', 'concurrent edit'));
  const transactions = vi.spyOn(db, 'transaction').mockImplementation(async work => {
    try { return await original(work); }
    catch (error) {
      if (error instanceof MonitoringError && error.code === 'EVENT_CONFLICT') {
        await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json=?,recovery_enabled=1,version=version+1',
          [JSON.stringify({ team_key: 'default', future: { enabled: false }, notifications: { owner: { enabled: false } } })]);
      }
      throw error;
    }
  });
  try {
    await tick();
    const config = (await current())!;
    expect(config.version).toBe(3); expect(config.recoveryEnabled).toBe(true);
    expect(JSON.parse(config.configJson)).toMatchObject({ active_engine: 'teclaw', high_protection: false,
      future: { enabled: false }, notifications: { owner: { enabled: false } } });
  } finally { conflict.mockRestore(); transactions.mockRestore(); }
});

it('does not close missing rows or other environments, and closes a deleted row even with damaged config', async () => {
  await tick();
  await db.exec("UPDATE ac_bots SET avernet_tenant='another'"); await tick();
  expect((await current())?.diagnosisEnabled).toBe(true);
  await db.exec("UPDATE ce_bot_diagnosis_recovery_config SET config_json='bad',recovery_enabled=1");
  await db.exec("UPDATE ac_bots SET avernet_tenant='teamclaw',is_delete=1");
  await db.exec("INSERT INTO ac_bots(id,bot_id,entity_id,env,status) VALUES(2,'demo_04','00123','pre','ACTIVE')");
  await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: false, configJson: 'bad' });
  expect(await new BotDiagnosisRecoveryConfigRepository(db).find({ ...bot, env: 'pre' })).toBeNull();
});

it.each([
  ['openclaw', 'personal', true], ['teclaw', 'personal', true], ['openclaw', 'service', true],
  ['teclaw', 'service', false], ['openclaw', 'desktop', false], ['hermes', 'personal', false],
] as const)('enrolls only supported pairs %s/%s', async (engine, kind, supported) => {
  await db.exec('UPDATE ac_bots SET active_engine=?,bot_type=?', [engine, kind]);
  await tick();
  expect(Boolean(await current())).toBe(supported);
  expect((await fetchScope()).count).toBe(Number(supported));
});

it.each(['PENDING', 'PROVISIONING', 'REACTIVATING', 'RELEASING', 'FAILED', 'OFFLINE', 'UNKNOWN'])(
  'keeps the switches on a supported Bot in %s and does not enroll a new one', async status => {
    await db.exec('UPDATE ac_bots SET status=?', [status]);
    await tick(); expect(await current()).toBeNull();
    await db.exec("UPDATE ac_bots SET status='ACTIVE'"); await tick();
    await db.exec('UPDATE ac_bots SET status=?', [status]);
    await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET diagnosis_enabled=0,recovery_enabled=1');
    await tick(); expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true, version: 1 });
  });

it.each([['teclaw','service','ACTIVE'], ['hermes','desktop','FAILED'], ['openclaw','desktop','OFFLINE']])(
  'withdraws an excluded %s/%s even for status %s, but preserves recovery', async (engine, kind, status) => {
    await tick(); const full = await fetchScope();
    await db.exec('UPDATE ac_bots SET active_engine=?,bot_type=?,status=?', [engine,kind,status]);
    const stale = { ...JSON.parse((await current())!.configJson), active_engine: engine, bot_type: kind };
    await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET recovery_enabled=1,config_json=?,gmt_modified=?',
      [JSON.stringify(stale), Date.parse(full.nextSince)/1000-1]);
    expect((await fetchScope()).items).toEqual([]);
    const delta = { ...query, mode: 'delta', since: full.nextSince };
    expect((await fetchScope(delta)).items).toEqual([expect.objectContaining({ diagnosis_enabled: 0 })]);
    await tick(); expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true });
    await db.exec("UPDATE ac_bots SET status='RELEASED'"); await tick();
    expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true });
  });


it('isolates broken metadata, withdraws it on delta and publishes repairs without affecting its neighbor', async () => {
  await db.exec("INSERT INTO ac_bots(id,bot_id,entity_id,env,status) VALUES (2,'demo_14','00123','prod','ACTIVE')");
  await tick();
  const full = await fetchScope();
  expect(full.count).toBe(2);
  const since = full.nextSince;
  const delta = { ...query, mode: 'delta', since };
  for (const value of ['bad', 'null', '[]', '{"notifications":{}}', '{"active_engine":"openclaw","bot_type":"personal","team_key":null,"high_protection":true}', '{}']) {
    await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json=?,version=version+1 WHERE bot_id=?', [value, bot.botId]);
    await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET gmt_modified=?', [Date.parse(since)/1000 - 1]);
    expect((await fetchScope()).items).toEqual([expect.objectContaining({ bot_id: 'demo_14' })]);
    expect((await fetchScope(delta)).items).toEqual(expect.arrayContaining([
      expect.objectContaining({ bot_id: 'demo_14', diagnosis_enabled: 1 }),
      expect.objectContaining({ bot_id: bot.botId, diagnosis_enabled: 0 }),
    ]));
    expect(await current()).toMatchObject({ diagnosisEnabled: true, configJson: value });
  }
  await tick();
  expect((await fetchScope()).count).toBe(2);
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET gmt_modified=?', [Date.parse(since)/1000 - 1]);
  expect((await fetchScope(delta)).items).toContainEqual(expect.objectContaining({ bot_id: bot.botId, diagnosis_enabled: 1, team_key: 'default' }));
});

it('repairs inherited team metadata by owner while preserving the directory entity and recovery configuration', async () => {
  const app = new AppConfigRepository(db);
  await app.create({ config_key: 'session_recovery_handbooks', config_json: JSON.stringify({
    bot_teams: { extra: ['prod|demo_04|001'] }, team_routes: { extra: { 'TC.MCP': ['old/handbook.md'] } },
  }) });
  await tick(); expect(await current()).toBeNull();
  const old = { future: 42, notifications: { owner: { enabled: true } } };
  await new BotDiagnosisRecoveryConfigRepository(db).replaceConfiguration(bot, { expectedVersion: 0,
    diagnosisEnabled: true, recoveryEnabled: true, updatedBy: 'test', configJson: JSON.stringify(old) });
  await tick(); await tick();
  expect(await current()).toMatchObject({ version: 2, recoveryEnabled: true });
  expect(JSON.parse((await current())!.configJson)).toEqual({ ...old, diagnosis_team_key: 'extra',
    active_engine: 'openclaw', bot_type: 'personal', high_protection: true });
  expect((await fetchScope()).items[0]).toMatchObject({ team_key: 'extra', high_protection: true, entity_id: bot.entityId });
  await db.exec("UPDATE ac_bots SET owner_id='002'"); await tick();
  expect((await fetchScope()).items[0]).toMatchObject({ team_key: 'default', high_protection: false });
  await app.update('session_recovery_handbooks', { config_json: '{}' });
  await db.exec("UPDATE ac_bots SET status='RELEASED',is_delete=1"); await tick();
  expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: false });
});

it('admits only the specifically filtered TeClaw service and withdraws it when the rule is removed', async () => {
  await db.exec("UPDATE ac_bots SET active_engine='teclaw',bot_type='service'");
  await tick(); expect(await current()).toBeNull();
  const repo = new BotDiagnosisRecoveryConfigRepository(db);
  const rule = { diagnosis_user_input_contains: 'run example workflow', private_field: 'hidden' };
  await repo.replaceConfiguration(bot, { expectedVersion: 0, updatedBy: 'test', diagnosisEnabled: false,
    recoveryEnabled: true, configJson: JSON.stringify(rule) });
  await tick(); const full = await fetchScope();
  expect(full.items).toEqual([expect.objectContaining({ engine: 'TE', bot_type: 'service',
    diagnosis_user_input_contains: rule.diagnosis_user_input_contains })]);
  expect(full.items[0]).not.toHaveProperty('private_field');
  const delta = { ...query, mode: 'delta', since: full.nextSince };
  for (const value of [null, ' ', 2, 'x'.repeat(1025), undefined]) {
    const raw = JSON.stringify({ ...JSON.parse((await current())!.configJson), diagnosis_user_input_contains: value });
    await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json=?,diagnosis_enabled=1,gmt_modified=?',
      [raw, Date.parse(full.nextSince)/1000 - 1]);
    expect((await fetchScope()).count).toBe(0);
    expect((await fetchScope(delta)).items).toEqual([expect.objectContaining({ diagnosis_enabled: 0 })]);
    await tick(); expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true });
  }
});
