import { distributedLockMigrations } from '@avernet/clawweb-shared/server/schema-distributed-lock';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { AppConfigRepository } from '@avernet/clawevolve/server/repositories/app-config-repository';
import { database } from './test-database.js';
import { diagnosisShard, readDiagnosisScope } from '../diagnosis-scope.js';
import { reconcileDiagnosisScope } from '../diagnosis-sync.js';
import { BotDiagnosisRecoveryConfigRepository } from '../../../repositories/bot-diagnosis-recovery-config-repository.js';

let db: IDatabase;
const bot = { botId: 'demo_04', entityId: '00123', env: 'prod' };
const query = { env: 'prod', shardId: '03', mode: 'full' };
const fetchScope = (args = query) => readDiagnosisScope(db, args);
const current = () => new BotDiagnosisRecoveryConfigRepository(db).find(bot);
const tick = async () => {
  // Advance only the isolated test lease, simulating the next hourly window.
  await db.exec("UPDATE clawweb_distributed_locks SET next_acquire_at_ms=0 WHERE scene='diagnosis-scope'", []);
  return reconcileDiagnosisScope(db);
};
beforeEach(async () => {
  db = database(':memory:');
  for (const version of [134, 154, 158]) {
    const m = [...migrations, ...distributedLockMigrations].find(m => m.version === version)!;
    await m.migrate?.(db);
    for (const sql of m.sql) await db.exec(db.dialect.renderDdl(sql));
  }
  await db.exec(`CREATE TABLE ac_bots (id INTEGER PRIMARY KEY,bot_id TEXT, entity_id TEXT, env TEXT, status TEXT,
    active_engine TEXT DEFAULT 'openclaw', bot_type TEXT DEFAULT 'personal', is_delete INTEGER DEFAULT 0,
    avernet_tenant TEXT DEFAULT 'teamclaw')`);
  await db.exec("INSERT INTO ac_bots(id,bot_id,entity_id,env,status) VALUES (1,'demo_04','00123','prod','ACTIVE')");
  await new AppConfigRepository(db).create({ config_key: 'session_recovery_teams', updated_by: 'test',
    config_json: JSON.stringify({ teams: { default: {}, extra: { high_protection: true } } }) });
});
afterEach(async () => { await db.close(); });

it('one scan across two hosts, stable versions, deleted ACTIVE dominates and recovery stays off', async () => {
  const spy = vi.spyOn(db, 'query');
  await Promise.all([reconcileDiagnosisScope(db), reconcileDiagnosisScope(db)]);
  await reconcileDiagnosisScope(db);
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
  await db.exec('DELETE FROM ce_app_config');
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
  await expect(reconcileDiagnosisScope(db)).rejects.toThrow('fault');
  expect(await current()).toBeNull();
  await db.exec('DROP TRIGGER reject_second');
  expect(await reconcileDiagnosisScope(db)).toEqual({ acquired: false });
  const [cooldown] = await db.query<{ remaining: number }>(`SELECT next_acquire_at_ms - ${db.dialect.nowMsSql} AS remaining
    FROM clawweb_distributed_locks WHERE scene='diagnosis-scope'`);
  expect(cooldown.remaining).toBeGreaterThan(3590000);
  await tick(); expect((await current())?.version).toBe(1);
});

it('serves internal GETs without a token through the production router and does not cache results', async () => {
  const { createMonitoringRouter } = await import('../../../routes/monitoring.js');
  const { createMonitoringRuntime } = await import('../monitoring-runtime.js');
  const { fixtureIntegration } = await import('./identity-fixtures.js');
  const { default: express } = await import('express');
  vi.stubEnv('SERVER_ENV', 'gray');
  vi.stubEnv('DIAGNOSIS_SCOPE_HOURLY', '0');
  const runtime = createMonitoringRuntime(() => db, Date.now, { ...fixtureIntegration,
    scope: { tenant: 'teamclaw', allowedTargetEnvs: ['prod'] }, isolatedStorageTenant: 'teamclaw' });
  const server = express().use('/api/insight/v1', createMonitoringRouter(runtime)).listen(0, '127.0.0.1');
  try {
    await new Promise<void>(resolve => server.once('listening', resolve));
    await tick();
    const url = `http://127.0.0.1:${(server.address() as {port: number}).port}/api/insight/v1/internal/monitoring/diagnosis-scope`;
    const path = url + '?mode=full&env=prod&shardId=03';
    expect((await fetch(path.replace('03','07'))).status).toBe(200);
    expect((await fetch(path.replace('03','11'))).status).toBe(400);
    expect((await fetch(path.replace('prod','pre'))).status).toBe(400);
    expect((await fetch(path + '&since=bad')).status).toBe(400);
    const response = await fetch(path);
    expect(response.status).toBe(200); expect(response.headers.get('Cache-Control')).toBe('no-store');
    expect(await response.json()).toMatchObject({ count: 1, env: 'prod', shardId: '03' });
  } finally { server.close(); vi.unstubAllEnvs(); }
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
    expect(await current()).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: false });
  });
