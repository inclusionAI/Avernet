import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { migrations } from '@avernet/clawweb-shared/server/schema';
import { database } from './test-database.js';
import { BotDiagnosisRecoveryConfigRepository } from '../../../repositories/bot-diagnosis-recovery-config-repository.js';
import { SqlMonitoringBotDirectory } from '../../../repositories/monitoring-bot-directory.js';
import { AppConfigRepository } from '@avernet/clawevolve/server/repositories/app-config-repository';
import { initializeMonitoringSqlite } from '../schema.js';
import { configureBots, replaceBotConfiguration } from '../bot-config-service.js';
import { createMonitoringBrowserService } from '../monitoring-browser-service.js';
import { MonitoringRepository } from '../../../repositories/monitoring-repository.js';
import { createMonitoringReferences } from '../target-ref.js';
import { parseBotNotifications } from '../bot-config-contracts.js';
import { migrateBotDiagnosisRecoveryConfigs } from '../bot-config-migration.js';
import { requireRecoveryEnabled, recoveryNotifications, recoveryConfigurations, recoveryExecutionConfiguration } from '../../repair/session-recovery/bot-configuration.js';

let db: IDatabase, configs: BotDiagnosisRecoveryConfigRepository, directory: SqlMonitoringBotDirectory;
const scope = { tenant: 'one', allowedTargetEnvs: ['pre', 'prod'] };
const principal = { ...scope, staffId: '001', isAuthenticated: true, isClawInsightAdmin: true };
const target = { botId: 'default', entityId: 'service-entity', env: 'prod' };
const refs = createMonitoringReferences();
beforeEach(async () => {
  db = database(':memory:');
  for (const version of [134, 154]) {
    const migration = migrations.find(m => m.version === version)!;
    await migration.migrate?.(db);
    for (const ddl of migration.sql) await db.exec(db.dialect.renderDdl(ddl));
  }
  await initializeMonitoringSqlite(db);
  await db.exec(`CREATE TABLE ac_bots (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id TEXT, entity_id TEXT, env TEXT, active_engine TEXT DEFAULT 'openclaw',
    bot_name TEXT DEFAULT 'Bot', owner_id TEXT, owner_name TEXT, avernet_tenant TEXT DEFAULT 'one', bot_type TEXT DEFAULT 'personal', is_delete INTEGER DEFAULT 0)`);
  await db.exec("CREATE TABLE ce_tasks (task_id TEXT, task_type TEXT, config_json TEXT)");
  configs = new BotDiagnosisRecoveryConfigRepository(db); directory = new SqlMonitoringBotDirectory(db, true);
});
afterEach(async () => { await db.close(); });
async function bot(botId = target.botId, env = 'prod', owner = '001', entity = target.entityId) {
  await db.exec('INSERT INTO ac_bots (bot_id, entity_id, env, owner_id) VALUES (?, ?, ?, ?)', [botId, entity, env, owner]);
}
const switches = (expectedVersion: number, enabled = true) => ({ diagnosisEnabled: enabled, recoveryEnabled: enabled, expectedVersion, updatedBy: '001' });

it('isolates complete target identities and rejects stale changes without losing JSON', async () => {
  await configs.setSwitches(target, switches(0));
  const raw = '{"notifications":{"owner":{"enabled":true}},"future":{"value":42}}';
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json = ?', [raw]);
  await configs.setSwitches(target, switches(1, false));
  await expect(configs.setSwitches(target, switches(1))).rejects.toMatchObject({ code: 'EVENT_CONFLICT' });
  await expect(configs.setSwitches(target, switches(0))).rejects.toMatchObject({ code: 'EVENT_CONFLICT' });
  expect(await configs.find(target)).toMatchObject({ configJson: raw, version: 2, recoveryEnabled: false });
  for (const other of [{ ...target, env: 'pre' }, { ...target, entityId: 'another' }, { ...target, botId: 'Default' }]) {
    expect(await configs.find(other)).toBeNull(); await configs.setSwitches(other, switches(0));
  }
  expect(await configs.findMany([])).toEqual([]);
});

it('resolves recovery Owner to the directory entity and fails closed after ownership changes', async () => {
  await bot(); await configs.setSwitches(target, switches(0));
  const request = { target: { bot_id: 'default', entity_id: '001', env: 'prod', engine: 'OC' } } as Parameters<typeof requireRecoveryEnabled>[1];
  await expect(requireRecoveryEnabled(configs, request)).resolves.toBeUndefined();
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json = ?', ['{"notifications":{"owner":{"enabled":true}}}']);
  expect((await recoveryNotifications(configs, request.target)).owner).toBe(true);
  await db.exec("UPDATE ac_bots SET owner_id = '002'");
  await expect(requireRecoveryEnabled(configs, request)).rejects.toMatchObject({ code: 'recovery_disabled' });
  expect((await recoveryNotifications(configs, request.target)).owner).toBe(false);
});

it('reads the Bot type in the existing directory query', async () => {
  await bot();
  await db.exec("UPDATE ac_bots SET bot_type = 'service'");
  const query = vi.spyOn(db, 'query');
  expect(await directory.get(target, scope)).toMatchObject({ botType: 'service' });
  expect(query).toHaveBeenCalledTimes(1);
  expect(query.mock.calls[0][0]).toContain('FROM ac_bots WHERE');
  query.mockRestore();
});

it('bulk updates all owner pages, excludes other owners and refuses admin write escalation', async () => {
  for (let i = 0; i < 61; i++) {
    await bot(`bot-${i}`);
    await bot(`bot-${i}`, 'pre');
  }
  const preTarget = { ...target, botId: 'bot-0', env: 'pre' };
  const missingPreTarget = { ...target, botId: 'bot-1', env: 'pre' };
  await configs.setSwitches(preTarget, switches(0));
  const preBefore = await configs.find(preTarget);
  await expect(configureBots(configs, directory, refs, principal, {
    botRef: refs.encode(preTarget, 'one'), enabled: false, version: 1,
  })).rejects.toMatchObject({ code: 'FORBIDDEN' });
  await bot('other', 'prod', '002');
  await bot('service');
  await db.exec("UPDATE ac_bots SET bot_type = 'service' WHERE bot_id = 'service'");
  const service = { ...target, botId: 'service' };
  await configs.setSwitches(service, switches(0));
  await expect(configureBots(configs, directory, refs, principal, { botRef: refs.encode(service, 'one'), enabled: false, version: 1 })).rejects.toMatchObject({ code: 'FORBIDDEN' });
  const result = await configureBots(configs, directory, refs, principal, { all: true, enabled: true });
  expect(result).toEqual({ updated: 61, failed: [] });
  expect(await configs.find(preTarget)).toEqual(preBefore);
  expect(await configs.find(missingPreTarget)).toBeNull();
  const created = await configs.findMany(Array.from({ length: 61 }, (_, i) => ({ ...target, botId: `bot-${i}` })));
  expect(created.every(row => row?.diagnosisEnabled && row.recoveryEnabled
    && JSON.parse(row.configJson).team_key === 'default'
    && parseBotNotifications(row.configJson).owner && parseBotNotifications(row.configJson).group)).toBe(true);
  const [count] = await db.query<{ count: number }>('SELECT COUNT(*) AS count FROM ce_bot_diagnosis_recovery_config');
  expect(count.count).toBe(63);
  await expect(configureBots(configs, directory, refs, principal, { botRef: refs.encode({ ...target, botId: 'other' }, 'one'), enabled: true, version: 0 })).rejects.toMatchObject({ code: 'FORBIDDEN' });
  expect(await configureBots(configs, directory, refs, principal, { all: true, enabled: false })).toEqual({ updated: 61, failed: [] });
  expect(await configs.find({ ...target, botId: 'bot-60' })).toMatchObject({ recoveryEnabled: false,
    configJson: created[60]!.configJson });
  expect(await configs.find(service)).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: true, version: 1 });
  expect(await configs.find(preTarget)).toEqual(preBefore);
  expect(await configs.find(missingPreTarget)).toBeNull();
  const preOnly = { ...principal, allowedTargetEnvs: ['pre'] };
  const search = vi.spyOn(directory, 'search');
  expect(await configureBots(configs, directory, refs, preOnly, { all: true, enabled: true })).toEqual({ updated: 0, failed: [] });
  expect(search).not.toHaveBeenCalled();
  search.mockRestore();
});

it.each([
  ['service', 'openclaw', '服务 Bot 请联系平台评估开启'],
  ['service', 'teclaw', '服务 Bot 请联系平台评估开启'],
  ['service', 'claude_code', '当前引擎暂不支持'],
  ['desktop', 'openclaw', '桌面 Bot 暂不支持'],
  ['desktop', 'teclaw', '桌面 Bot 暂不支持'],
  ['personal', 'claude_code', '当前引擎暂不支持'],
  ['personal', 'moltis', '当前引擎暂不支持'],
  ['personal', '', '当前引擎暂不支持'],
  ['personal', null, '当前引擎暂不支持'],
  ['unknown', 'openclaw', '当前 Bot 类型暂不支持'],
  [null, 'teclaw', '当前 Bot 类型暂不支持'],
])('shows and enforces the same owner restriction for type=%s engine=%s', async (botType, engine, reason) => {
  await bot('blocked-existing'); await bot('blocked-new');
  await db.exec('UPDATE ac_bots SET bot_type = ?, active_engine = ?', [botType, engine]);
  const existing = { ...target, botId: 'blocked-existing' }, missing = { ...target, botId: 'blocked-new' };
  await configs.replaceConfiguration(existing, { ...switches(0), configJson: '{"future":{"keep":true}}' });
  const before = await configs.find(existing);
  const browser = createMonitoringBrowserService(new MonitoringRepository(db), directory, refs, scope, Date.now, configs);
  const page = await browser.options(principal, { env: 'prod' });
  expect(page.items).toHaveLength(2);
  expect(page.items.every(item => item.configurationDisabledReason === reason)).toBe(true);
  expect(await browser.status(principal, refs.encode(existing, 'one'), {})).toMatchObject({ configurationDisabledReason: reason });
  for (const enabled of [true, false]) {
    for (const [t, version] of [[existing, 1], [missing, 0]] as const) {
      await expect(configureBots(configs, directory, refs, principal, {
        botRef: refs.encode(t, 'one'), enabled, version,
      })).rejects.toMatchObject({ code: 'FORBIDDEN', message: reason });
    }
  }
  await bot('supported');
  for (const enabled of [true, false]) {
    expect(await configureBots(configs, directory, refs, principal, { all: true, enabled })).toEqual({ updated: 1, failed: [] });
    expect(await configs.find(existing)).toEqual(before);
    expect(await configs.find(missing)).toBeNull();
    expect(await configs.find({ ...target, botId: 'supported' })).toMatchObject({ diagnosisEnabled: enabled, recoveryEnabled: enabled });
  }
});

it.each(['openclaw', 'teclaw'])('allows personal %s Bots through single and bulk owner controls', async engine => {
  await bot();
  await db.exec('UPDATE ac_bots SET active_engine = ?', [engine]);
  const browser = createMonitoringBrowserService(new MonitoringRepository(db), directory, refs, scope, Date.now, configs);
  expect((await browser.options(principal, { env: 'prod' })).items[0]).toMatchObject({ activeEngine: engine, botType: 'personal' });
  expect((await browser.options(principal, { env: 'prod' })).items[0].configurationDisabledReason).toBeUndefined();
  for (const [version, enabled] of [[0, true], [1, false]] as const) {
    expect(await configureBots(configs, directory, refs, principal, { botRef: refs.encode(target, 'one'), enabled, version }))
      .toEqual({ updated: 1, failed: [] });
    expect(await configs.find(target)).toMatchObject({ diagnosisEnabled: enabled, recoveryEnabled: enabled });
  }
  for (const enabled of [true, false]) {
    expect(await configureBots(configs, directory, refs, principal, { all: true, enabled })).toEqual({ updated: 1, failed: [] });
    expect(await configs.find(target)).toMatchObject({ diagnosisEnabled: enabled, recoveryEnabled: enabled });
  }
});

it.each([
  ['bot_type', 'desktop'], ['active_engine', 'claude_code'],
])('rechecks changed %s before bulk writes', async (column, value) => {
  await bot();
  const get = directory.get.bind(directory);
  vi.spyOn(directory, 'get').mockImplementation(async (...args) => {
    await db.exec(`UPDATE ac_bots SET ${column} = ?`, [value]);
    return get(...args);
  });
  expect(await configureBots(configs, directory, refs, principal, { all: true, enabled: true })).toEqual({ updated: 0, failed: [] });
  expect(await configs.find(target)).toBeNull();
});

it.each(['', '{}', 'null', '[]', '{', '{"notifications":null}', '{"notifications":{"owner":{"enabled":"true"}}}',
  '{"notifications":{"owner":{"enabled":true},"group":null}}', '{"notifications":{"owner":{"enabled":true},"group":{"enabled":true,"route_id":7}}}'])('disables both channels for absent or invalid notification JSON %s', raw => {
  expect(parseBotNotifications(raw)).toEqual({ owner: false, group: null });
});
it('allows independent explicit channels and extensible top-level config', () => {
  expect(parseBotNotifications('{"future":{},"notifications":{"owner":{"enabled":true},"group":{"enabled":true,"route_id":"team_a"}}}'))
    .toEqual({ owner: true, group: { routeId: 'team_a' } });
});

it.each([0, 1])('dry-runs migration with legacy Owner enabled=%s and preserves edited rows on rerun', async enabled => {
  await bot('a'); await bot('b'); await bot('c', 'pre');
  const app = new AppConfigRepository(db);
  await app.create({ config_key: 'session_recovery_allowlist', config_json: JSON.stringify({ allowed_bots: ['a', 'b'].map(bot_id => ({ bot_id, entity_id: target.entityId, env: 'prod' })) }) });
  await app.create({ config_key: 'session_recovery_owner_notifications', config_json: JSON.stringify({ bot_overrides: [{ bot_id: 'a', entity_id: '001', env: 'prod', enabled: true }, { bot_id: 'b', entity_id: '001', env: 'prod', enabled: false }] }) });
  await app.update('session_recovery_owner_notifications', { enabled });
  await app.create({ config_key: 'session_recovery_notifications', config_json: JSON.stringify({ webhook: 'https://business.invalid/send', timeout_seconds: 10,
    bot_webhooks: ['a', 'b'].map(bot_id => ({ bot_id, entity_id: '001', webhook: 'https://private.invalid/send' })) }) });
  await db.exec("INSERT INTO ce_tasks VALUES ('SR-history', 'session_recovery', ?)", [JSON.stringify({ request: { target: { bot_id: 'c', entity_id: '001', env: 'pre' } } })]);
  const dry = await migrateBotDiagnosisRecoveryConfigs(db, directory, scope, { updatedBy: '001' });
  expect(dry).toMatchObject({ applied: false, routeCount: 1, skipped: 0, warnings: [] });
  expect(dry.planned).toHaveLength(2);
  expect(await configs.find({ ...target, botId: 'a' })).toBeNull();
  expect(dry.planned.map(item => item.botId)).toEqual(['a', 'b']);
  expect(JSON.stringify(dry)).not.toMatch(/https:/);
  await migrateBotDiagnosisRecoveryConfigs(db, directory, scope, { updatedBy: '001', apply: true });
  const a = (await configs.find({ ...target, botId: 'a' }))!, b = (await configs.find({ ...target, botId: 'b' }))!;
  expect(a.recoveryEnabled).toBe(true); expect(a.diagnosisEnabled).toBe(false);
  expect(parseBotNotifications(a.configJson).owner).toBe(enabled === 1); expect(parseBotNotifications(b.configJson).owner).toBe(false);
  expect(parseBotNotifications(a.configJson).group).toEqual(parseBotNotifications(b.configJson).group);
  await configs.setSwitches(a, switches(1, false));
  const repeat = await migrateBotDiagnosisRecoveryConfigs(db, directory, scope, { updatedBy: '001', apply: true });
  expect(repeat.planned).toEqual([]); expect(repeat.skipped).toBe(2);
  expect((await configs.find(a))?.recoveryEnabled).toBe(false);
});


async function legacy() {
  await bot();
  const app = new AppConfigRepository(db);
  await app.create({ config_key: 'session_recovery_allowlist', config_json: JSON.stringify({ allowed_bots: [
    { bot_id: target.botId, entity_id: target.entityId, env: target.env },
  ] }) });
  await app.create({ config_key: 'session_recovery_owner_notifications', config_json: JSON.stringify({
    bot_overrides: [{ bot_id: 'default', entity_id: '001', env: 'prod', enabled: true }],
  }) });
  await app.create({ config_key: 'session_recovery_notifications', config_json: JSON.stringify({
    webhook: 'https://business.invalid/send', timeout_seconds: 10,
    bot_webhooks: [{ bot_id: 'default', entity_id: '001', webhook: 'https://private.invalid/send' }],
  }) });
  return app;
}
const recoveryRequest = { target: { bot_id: 'default', entity_id: '001', env: 'prod', engine: 'OC' } } as Parameters<typeof requireRecoveryEnabled>[1];
const disabledNotifications = { owner: false, group: null };

it('reads legacy admission and exact Owner notification overrides until a new row exists', async () => {
  const app = await legacy();
  const source = await app.findByKey('session_recovery_allowlist');
  await expect(requireRecoveryEnabled(configs, recoveryRequest, app)).resolves.toBeUndefined();
  expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual({ owner: true,
    group: { webhook: 'https://private.invalid/send', timeout_seconds: 10 } });
  expect((await recoveryConfigurations(configs, [target], app))[0]).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true, version: 0 });
  // The single UI action writes only the new table. Explicit false wins over the legacy allowlist.
  await configureBots(configs, directory, refs, principal, { botRef: refs.encode(target, 'one'), enabled: false, version: 0 });
  await expect(requireRecoveryEnabled(configs, recoveryRequest, app)).rejects.toMatchObject({ code: 'recovery_disabled' });
  expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual({ owner: true, group: null });
  expect((await recoveryConfigurations(configs, [target], app))[0]).toMatchObject({ recoveryEnabled: false, version: 1 });
  expect(await app.findByKey('session_recovery_allowlist')).toEqual(source);
});


it('disables legacy Owner overrides with the row switch while leaving group policy independent', async () => {
  const app = await legacy();
  await app.update('session_recovery_owner_notifications', { enabled: 0 });
  expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual({ owner: false,
    group: { webhook: 'https://private.invalid/send', timeout_seconds: 10 } });
});

it('preserves Bot, directory entity, Owner and environment boundaries for legacy admission', async () => {
  const app = await legacy();
  for (const patch of [{ bot_id: 'Default' }, { entity_id: '1' }, { env: 'pre' }]) {
    const request = { target: { ...recoveryRequest.target, ...patch } } as typeof recoveryRequest;
    await expect(requireRecoveryEnabled(configs, request, app)).rejects.toMatchObject({ code: 'recovery_disabled' });
    expect(await recoveryNotifications(configs, request.target, app)).toEqual(disabledNotifications);
  }
  await app.update('session_recovery_allowlist', { config_json: JSON.stringify({ allowed_bots: [
    { bot_id: target.botId, entity_id: '001', env: 'prod' }, // Owner is not the directory entity.
  ] }) });
  await expect(requireRecoveryEnabled(configs, recoveryRequest, app)).rejects.toMatchObject({ code: 'recovery_disabled' });
  await bot(); // Ambiguous directory identity must not fall back, even with matching legacy notifications.
  expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual(disabledNotifications);
});

it('never turns new-table errors into absence or falls back after invalid new notification settings', async () => {
  const app = await legacy();
  const read = vi.spyOn(app, 'findByKey');
  const fail = vi.spyOn(configs, 'find').mockRejectedValue(new Error('new table unavailable'));
  await expect(requireRecoveryEnabled(configs, recoveryRequest, app)).rejects.toMatchObject({ code: 'recovery_configuration_unavailable' });
  expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual(disabledNotifications);
  expect(read).not.toHaveBeenCalled();
  fail.mockRestore();
  await configs.setSwitches(target, switches(0));
  for (const raw of ['{}', '{', '{"notifications":{"owner":{"enabled":"true"}}}', '{"notifications":{"group":{"enabled":true,"route_id":"missing"}}}']) {
    await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json = ?', [raw]);
    expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual(disabledNotifications);
  }
  expect(read.mock.calls.flat()).not.toContain('session_recovery_notifications');
  expect(read.mock.calls.flat()).not.toContain('session_recovery_owner_notifications');
});

it('keeps the migrated Bot independent of legacy availability and uses only its referenced group', async () => {
  const app = await legacy();
  await configs.setSwitches(target, switches(0));
  await db.exec('UPDATE ce_bot_diagnosis_recovery_config SET config_json = ?', [JSON.stringify({
    notifications: { owner: { enabled: true }, group: { enabled: true, route_id: 'test_group' } },
  })]);
  await app.create({ config_key: 'session_recovery_notification_routes', config_json: JSON.stringify({ routes: {
    test_group: { webhook: 'https://new-private.invalid/send', timeout_seconds: 5 },
  } }) });
  await db.exec('UPDATE ce_app_config SET config_json = ? WHERE config_key = ?', ['{', 'session_recovery_allowlist']);
  await db.exec('UPDATE ce_app_config SET config_json = ? WHERE config_key = ?', ['{', 'session_recovery_notifications']);
  await expect(requireRecoveryEnabled(configs, recoveryRequest, app)).resolves.toBeUndefined();
  expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual({ owner: true,
    group: { webhook: 'https://new-private.invalid/send', timeout_seconds: 5 } });
  await configs.setSwitches(target, switches(1, false));
  await expect(requireRecoveryEnabled(configs, recoveryRequest, app)).rejects.toMatchObject({ code: 'recovery_disabled' });
  // Closing admission does not cancel notification work for an existing task.
  expect((await recoveryNotifications(configs, recoveryRequest.target, app)).group?.webhook).toBe('https://new-private.invalid/send');
  await app.update('session_recovery_notification_routes', { enabled: 0 });
  expect((await recoveryNotifications(configs, recoveryRequest.target, app)).group).toBeNull();
});

it('does not write diagnosis-only, notification-only or historical targets during migration', async () => {
  const app = await legacy();
  await bot('diagnosed'); await bot('notified'); await bot('historical');
  await db.exec("INSERT INTO ce_tasks VALUES ('SR-old', 'session_recovery', ?)", [JSON.stringify({ request: {
    target: { bot_id: 'historical', entity_id: '001', env: 'prod' },
  } })]);
  await app.update('session_recovery_owner_notifications', { config_json: JSON.stringify({ bot_overrides: [
    { bot_id: 'notified', entity_id: '001', env: 'prod', enabled: true },
  ] }) });
  const read = vi.spyOn(db, 'query');
  const result = await migrateBotDiagnosisRecoveryConfigs(db, directory, scope, { updatedBy: '001', apply: true });
  expect(result.planned.map(item => item.botId)).toEqual(['default']);
  expect(result.planned[0]).toMatchObject({ diagnosisEnabled: false, recoveryEnabled: true });
  expect(read.mock.calls.some(([sql]) => sql.includes('insight_monitoring') || sql.includes('FROM ce_tasks'))).toBe(false);
  expect(await configs.findMany(['diagnosed', 'notified', 'historical'].map(botId => ({ ...target, botId })))).toEqual([null, null, null]);
});

it('keeps legacy ownership until an explicit team is saved and resolves team resources in one boundary', async () => {
  const app = await legacy();
  await app.create({ config_key: 'session_recovery_handbooks', config_json: JSON.stringify({
    bot_teams: { old: ['prod|default|001'] }, team_routes: { old: { 'TC.MCP': ['old/handbook.md'] },
      '97': { 'TC.MCP': ['skill/handbook.md'] } },
  }) });
  await app.create({ config_key: 'session_recovery_teams', config_json: JSON.stringify({ teams: {
    '97': { notification_route_id: 'team_97', llm: { api_key_mist_key: 'team-model' } },
  } }) });
  await app.create({ config_key: 'session_recovery_notification_routes', config_json: JSON.stringify({ routes: {
    team_97: { webhook: 'https://team.invalid/send', timeout_seconds: 5 },
    own: { webhook: 'https://own.invalid/send', timeout_seconds: 5 },
  } }) });
  const request = { ...recoveryRequest, tc_fault_label: 'TC.MCP.PERMISSION' };
  await configs.setSwitches(target, switches(0));
  expect(await recoveryExecutionConfiguration(request, app, configs)).toMatchObject({ handbook: { teamKey: 'old' }, modelApiKeyRef: null });
  const config = { team_key: '97', notifications: { owner: { enabled: true }, group: { enabled: true } } };
  await configs.replaceConfiguration(target, { ...switches(1), configJson: JSON.stringify(config) });
  expect(await recoveryExecutionConfiguration(request, app, configs)).toMatchObject({
    handbook: { teamKey: '97', chapters: expect.arrayContaining(['custom/97/skill/handbook.md']) }, modelApiKeyRef: 'team-model',
  });
  expect(await recoveryNotifications(configs, request.target, app)).toEqual({ owner: true, group: { webhook: 'https://team.invalid/send', timeout_seconds: 5 } });
  for (const [route, expected] of [['own', 'https://own.invalid/send'], ['missing', null]] as const) {
    const current = (await configs.find(target))!;
    await configs.replaceConfiguration(target, { ...switches(current.version), configJson: JSON.stringify({ ...config,
      notifications: { ...config.notifications, group: { enabled: true, route_id: route } } }) });
    expect((await recoveryNotifications(configs, request.target, app)).group?.webhook ?? null).toBe(expected);
  }
  const current = (await configs.find(target))!;
  await configs.replaceConfiguration(target, { ...switches(current.version), configJson: JSON.stringify({ ...config, team_key: 'default' }) });
  expect(await recoveryNotifications(configs, request.target, app)).toEqual({ owner: true, group: null });
  expect(await recoveryExecutionConfiguration(request, app, configs)).toMatchObject({ handbook: { teamKey: null }, modelApiKeyRef: null });
  await configureBots(configs, directory, refs, principal, { all: true, enabled: false });
  expect((await configs.find(target))?.configJson).toBe(JSON.stringify({ ...config, team_key: 'default' }));
});

it('does not recover malformed team configuration through legacy resources', async () => {
  const app = await legacy();
  await configs.replaceConfiguration(target, { ...switches(0), configJson: JSON.stringify({ team_key: '97',
    notifications: { owner: { enabled: true }, group: { enabled: true } } }) });
  await expect(recoveryExecutionConfiguration(recoveryRequest, app, configs)).rejects.toMatchObject({ code: 'recovery_configuration_invalid' });
  expect(await recoveryNotifications(configs, recoveryRequest.target, app)).toEqual(disabledNotifications);
  // Admission is independent of the availability of team resources.
  await expect(requireRecoveryEnabled(configs, recoveryRequest, app)).resolves.toBeUndefined();
});

it('does not retrofit enrollment defaults onto existing historical JSON', async () => {
  await bot();
  await configs.setSwitches(target, switches(0, false));
  await configureBots(configs, directory, refs, principal, { botRef: refs.encode(target, 'one'), enabled: true, version: 1 });
  expect(await configs.find(target)).toMatchObject({ diagnosisEnabled: true, recoveryEnabled: true, configJson: '{}', version: 2 });
});

it('scopes options, versions and writes to the space and the current Bot grant', async () => {
  const member = { ...principal, isClawInsightAdmin: false };
  await bot('own');
  await bot('collaborating', 'prod', '002', 'collab-entity');
  await bot('view-only', 'prod', '003');
  await bot('outside');
  await bot('service', 'prod', '002', 'service-directory-entity');
  await bot('desktop', 'prod', '001', '001');
  await db.exec("UPDATE ac_bots SET bot_type='desktop' WHERE bot_id='desktop'");
  await db.exec("UPDATE ac_bots SET bot_type='service' WHERE bot_id='service'");
  const roster = (await directory.search({ principal, scope: 'all', q: '', limit: 50, after: null })).items;
  const listBots = vi.fn(async (_principal, spaceId: string) =>
    roster.filter(row => spaceId === '123' ? row.botId !== 'outside' : row.botId === 'outside'));
  let retainedGrant = true;
  const configurableBot = vi.fn(async (_principal, _spaceId, row: typeof roster[number]) =>
    row.ownerId === member.staffId || (row.botId === 'collaborating' && retainedGrant) ? row : null);
  const browser = createMonitoringBrowserService(new MonitoringRepository(db), directory, refs, scope, Date.now,
    configs, undefined, undefined, { listBots, configurableBot });
  const get = (botId: string) => roster.find(row => row.botId === botId)!;
  await configs.replaceConfiguration(get('collaborating'), { ...switches(0, false), configJson: '{"tag":"keep"}' });
  await configs.setSwitches(get('service'), switches(0));

  const options = await browser.options(member, { scope: 'mine', env: 'prod', spaceId: '123', limit: '10' });
  expect(options.items.map(row => [row.botId, row.canConfigure])).toEqual([
    ['desktop', false], ['service', false], ['view-only', false], ['collaborating', true], ['own', true],
  ]);
  expect(options.items[0]).toMatchObject({ botType: 'desktop', configurationDisabledReason: '桌面 Bot 暂不支持' });
  expect(options.items[1]).toMatchObject({ configuration: { recoveryEnabled: true, version: 1 } });
  expect(options.items[3]).toMatchObject({ configuration: { recoveryEnabled: false, version: 1 } });
  const page = await browser.options(member, { env: 'prod', spaceId: '123', limit: '1' });
  await expect(browser.options(member, { env: 'prod', spaceId: '456', limit: '1', cursor: page.nextCursor! }))
    .rejects.toMatchObject({ code: 'INVALID_EVENT' });
  expect((await browser.options(member, { env: 'prod', spaceId: '123', q: 'collaborating', limit: '1' })).items)
    .toEqual([expect.objectContaining({ botId: 'collaborating' })]);

  const set = (botId: string, version: number, spaceId?: string) =>
    browser.configure!(member, { botRef: refs.encode(get(botId), 'one'), enabled: true, version, ...(spaceId && { spaceId }) });
  await expect(set('outside', 0, '123')).rejects.toMatchObject({ code: 'BOT_NOT_FOUND' });
  await expect(set('view-only', 0, '123')).rejects.toMatchObject({ code: 'FORBIDDEN' });
  await expect(set('desktop', 0, '123')).rejects.toMatchObject({ code: 'FORBIDDEN', message: '桌面 Bot 暂不支持' });
  await expect(set('collaborating', 1)).rejects.toMatchObject({ code: 'FORBIDDEN' });
  await expect(set('collaborating', 0, '123')).rejects.toMatchObject({ code: 'EVENT_CONFLICT' });
  await expect(set('collaborating', 1, '123')).resolves.toEqual({ updated: 1, failed: [] });
  expect(await configs.find(get('collaborating'))).toMatchObject({
    diagnosisEnabled: true, recoveryEnabled: true, version: 2, configJson: '{"tag":"keep"}',
  });

  retainedGrant = false;
  await expect(browser.configure!(member, { all: true, enabled: false, spaceId: '123' })).resolves.toEqual({ updated: 1, failed: [] });
  expect(await configs.find(get('own'))).toMatchObject({ recoveryEnabled: false });
  expect(await configs.find(get('collaborating'))).toMatchObject({ recoveryEnabled: true, version: 2 });
  expect(await configs.find(get('service'))).toMatchObject({ recoveryEnabled: true, version: 1 });
  expect(await configs.find(get('outside'))).toBeNull();
  expect(await configs.find(get('desktop'))).toBeNull();
});


it('preserves verified collaboration metadata without converting it to configuration authority', async () => {
  await bot('cross-space', 'prod', '002', 'collaborator-entity');
  const roster = (await directory.search({ principal, scope: 'all', q: '', limit: 50, after: null })).items
    .map(row => ({ ...row, isCollaborator: true, ownerVerified: false }));
  const browser = createMonitoringBrowserService(new MonitoringRepository(db), directory, refs, scope, Date.now,
    configs, undefined, undefined, { listBots: async () => roster, configurableBot: async () => null });
  const [option] = (await browser.options(principal, { spaceId: '123' })).items;
  expect(option).toMatchObject({ isCollaborator: true, ownerVerified: false, canConfigure: false });
  await expect(browser.configure!(principal, { spaceId: '123', botRef: option.botRef, enabled: true, version: 0 }))
    .rejects.toMatchObject({ code: 'FORBIDDEN' });
  expect(await configs.find(roster[0])).toBeNull();
});

it.each(['service', 'desktop'])('prioritizes unsupported environment over %s restrictions in space options', async (botType) => {
  await bot('pre-bot', 'pre');
  await db.exec('UPDATE ac_bots SET bot_type = ?', [botType]);
  const roster = (await directory.search({ principal, scope: 'all', q: '', limit: 50, after: null })).items;
  const configurableBot = vi.fn(async () => roster[0]);
  const browser = createMonitoringBrowserService(new MonitoringRepository(db), directory, refs, scope, Date.now,
    configs, undefined, undefined, { listBots: async () => roster, configurableBot });
  expect((await browser.options(principal, { spaceId: '123' })).items[0]).toMatchObject({
    canConfigure: false, configurationDisabledReason: '仅支持生产环境 Bot 的诊断自愈配置',
  });
  expect(configurableBot).toHaveBeenCalledWith(principal, '123', roster[0]);
});


it.each([
  ['pre', 'personal'], ['pre', 'service'], ['pre', 'desktop'],
  ['prod', 'personal'], ['prod', 'service'], ['prod', 'desktop'],
])('reports missing configuration permission before %s / %s eligibility', async (env, botType) => {
  await bot('view-only-bot', env, '002');
  await db.exec('UPDATE ac_bots SET bot_type = ?', [botType]);
  const roster = (await directory.search({ principal, scope: 'all', q: '', limit: 50, after: null })).items;
  const configurableBot = vi.fn(async () => null);
  const browser = createMonitoringBrowserService(new MonitoringRepository(db), directory, refs, scope, Date.now,
    configs, undefined, undefined, { listBots: async () => roster, configurableBot });
  const [option] = (await browser.options(principal, { spaceId: '123' })).items;
  expect(option).toMatchObject({ canConfigure: false,
    configurationDisabledReason: '仅 Bot 所有者和已获编辑权限的协作者可以修改配置' });
  expect(configurableBot).toHaveBeenCalledWith(principal, '123', roster[0]);
  expect(await configs.find(roster[0])).toBeNull();
});

it('only routes the configured Bot, even when its sibling has the same owner and team', async () => {
  const gray = 'clawevolve-session-recovery-gray-20261216152030';
  for (const botId of ['first', 'second']) {
    await bot(botId);
    await configs.replaceConfiguration({ ...target, botId }, { ...switches(0),
      configJson: JSON.stringify({ team_key: 'default', ...(botId === 'first' ? { recovery_release: gray } : {}) }) });
  }
  for (const botId of ['first', 'second']) {
    const resolved = await recoveryExecutionConfiguration({ event_id: 'event', delivery_key: 'key',
      session_key: 'session', tc_fault_label: null, diagnosis: 'test', execution_level: 'approval',
      target: { bot_id: botId, entity_id: principal.staffId, env: 'prod', engine: 'OC' } }, undefined, configs);
    expect(resolved.recoveryRelease).toBe(botId === 'first' ? gray : undefined);
  }
});

it('rejects arbitrary package names and paths before saving a Bot configuration', async () => {
  const directoryBot = { ...target, directoryId: 'row', activeEngine: 'openclaw', botName: 'test',
    ownerId: principal.staffId, ownerName: null };
  for (const recovery_release of ['../other', 'clawevolve-repair-v2', 'clawevolve-session-recovery-gray-v1',
    'clawevolve-session-recovery-gray-20261216152030.tar', '', null, 123]) {
    await expect(replaceBotConfiguration(configs, directoryBot, 'admin', { diagnosisEnabled: true,
      recoveryEnabled: true, version: 0, configJson: JSON.stringify({ recovery_release }) })).rejects.toThrow(/recovery_release/);
  }
  expect(await configs.find(target)).toBeNull();
});


it('derives roster fields on every admin PUT without overriding legacy recovery ownership', async () => {
  await bot();
  const item = (await directory.get(target, scope))!;
  const app = new AppConfigRepository(db);
  await app.create({ config_key: 'session_recovery_handbooks', config_json: JSON.stringify({
    bot_teams: { old: ['prod|default|001'] }, team_routes: { old: { 'TC.MCP': ['old/handbook.md'] } },
  }) });
  await app.create({ config_key: 'session_recovery_teams', config_json: JSON.stringify({ teams: {
    old: { high_protection: true, llm: { api_key_mist_key: 'team-model' } }, default: {},
  } }) });
  const request = { ...recoveryRequest, tc_fault_label: 'TC.MCP.PERMISSION' };
  const put = (version: number, config: object) => replaceBotConfiguration(configs, item, 'admin', {
    version, diagnosisEnabled: true, recoveryEnabled: true, configJson: JSON.stringify(config),
  }, app);
  const before = await recoveryExecutionConfiguration(request, app, configs);
  expect(before).toMatchObject({ handbook: { teamKey: 'old' }, quotaPool: 'high', modelApiKeyRef: null });
  for (const version of [0, 1]) {
    const result = await put(version, version ? { active_engine: 'teclaw', bot_type: 'desktop', high_protection: false, diagnosis_team_key: 'wrong' } : {});
    expect(JSON.parse(result.configJson)).toEqual({ active_engine: 'openclaw', bot_type: 'personal', high_protection: true, diagnosis_team_key: 'old' });
    expect(await recoveryExecutionConfiguration(request, app, configs)).toEqual(before);
  }
  await expect(put(2, { future: 'x'.repeat(8150) })).rejects.toMatchObject({ code: 'INVALID_EVENT' });
  const explicit = await put(2, { team_key: 'default', diagnosis_team_key: 'old', high_protection: true });
  expect(JSON.parse(explicit.configJson)).toEqual({ active_engine: 'openclaw', bot_type: 'personal', high_protection: false, team_key: 'default' });
  expect(await recoveryExecutionConfiguration(request, app, configs)).toMatchObject({ teamKey: 'default', quotaPool: 'normal' });
});

it('validates a TeClaw input filter on admin writes and preserves recovery', async () => {
  const item = { ...target, directoryId: 'row', activeEngine: 'teclaw', botType: 'service',
    botName: 'test', ownerId: principal.staffId, ownerName: null };
  const app = new AppConfigRepository(db);
  await app.create({ config_key: 'session_recovery_teams', config_json: '{"teams":{"default":{}}}' });
  const put = (phrase: unknown, activeEngine = 'teclaw') => replaceBotConfiguration(configs,
    { ...item, activeEngine }, 'admin', { version: 0, diagnosisEnabled: true, recoveryEnabled: true,
      configJson: JSON.stringify({ team_key: 'default', diagnosis_user_input_contains: phrase }) }, app);
  for (const value of [null, 1, '', ' ', 'a'.repeat(1025)]) await expect(put(value)).rejects.toThrow(/输入过滤/);
  await expect(put('run example', 'openclaw')).rejects.toThrow(/输入过滤/);
  const saved = await put('run example');
  expect(saved.recoveryEnabled).toBe(true);
  expect(JSON.parse(saved.configJson)).toMatchObject({ diagnosis_user_input_contains: 'run example', bot_type: 'service' });
});
