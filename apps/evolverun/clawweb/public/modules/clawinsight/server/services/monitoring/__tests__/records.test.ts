import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { database } from './test-database.js';
import { initializeMonitoringSqlite } from '../schema.js';
import { appendRecoveryResult } from '../../../repositories/monitoring-recovery-results.js';
import { MonitoringRecordsRepository } from '../../../repositories/monitoring-records-repository.js';
import { createMonitoringRecordsService, parseMonitoringRecordsQuery } from '../records.js';
import type { MonitoringSpaceSettings, MonitoringPrincipal } from '../directory-contracts.js';
let db: IDatabase, repo: MonitoringRecordsRepository;
const target = { botId: 'bot', entityId: 'owner', env: 'prod' };
const query = (extra = {}) => parseMonitoringRecordsQuery({ spaceId: '42', ...extra }, 100000);
async function diagnosis(id: string, extra: { decision?: string; category?: string | null; handler?: string | null; time?: number; owner?: string; results?: unknown[]; latestEffect?: string | null } = {}) {
  await db.exec(`INSERT INTO insight_monitoring_diagnose
    (event_id, schema_version, bot_id, entity_id, env, engine, diagnosed_at_ms, decision, business_problem_category,
     handler_name, tc_fault_label, human_intervention, received_at_ms, self_healing_results, latest_recovery_effect)
    VALUES (?, 'claw-monitoring/diagnosis-event/v4', 'bot', ?, 'prod', 'OC', ?, ?, ?, ?, ?, 0, 1, ?, ?)`,
    [id, extra.owner ?? 'owner', extra.time ?? 100, extra.decision ?? 'ALERT', 'category' in extra ? extra.category : '外部服务异常',
      extra.handler ?? 'NOT_COMPLETED', extra.decision === 'PASS' ? null : 'TC.MCP.DATA', JSON.stringify(extra.results ?? []), extra.latestEffect ?? null]);
}
async function task(id: string, eventId: string, owner = 'owner', localEffect?: string,
  extra: { status?: string; completionReason?: string } = {}) {
  await db.exec('INSERT INTO ce_tasks (task_id, user_id, bot_id, task_type, gmt_create, config_json) VALUES (?, ?, ?, ?, ?, ?)',
    [id, owner, 'bot', 'session_recovery', 1, JSON.stringify({ request: { event_id: eventId, session_key: 'session', target: { bot_id: 'bot', entity_id: owner, env: 'prod' } }, status: 'completed', phase: 'verify', ...(localEffect ? { judgment: { effect: localEffect } } : {}), ...extra })]);
}
beforeEach(async () => {
  db = database(':memory:'); await initializeMonitoringSqlite(db);
  await db.exec('CREATE TABLE ce_tasks (id INTEGER PRIMARY KEY, task_id TEXT, user_id TEXT, bot_id TEXT, task_type TEXT, gmt_create INTEGER, config_json TEXT)');
  await db.exec('CREATE INDEX idx_records_test_owner ON ce_tasks(user_id, bot_id)');
  repo = new MonitoringRecordsRepository(db);
});
afterEach(async () => { await db?.close(); });
describe('TC diagnosis and recovery records', () => {
  it('excludes yielded recoveries from successful recovery counts before pagination and preserves reported effects', async () => {
    for (let i = 0; i < 13; i++) {
      for (const yielded of [false, true]) {
        const id = `${yielded ? 'yielded' : 'success'}-${i}`;
        await diagnosis(id, { latestEffect: 'recovered' });
        await task('SR-' + id, id, 'owner', 'recovered', yielded ? { completionReason: 'user_continued' } : {});
      }
    }
    await diagnosis('waiting', { latestEffect: 'recovered' });
    await task('SR-waiting', 'waiting', 'owner', 'recovered', { status: 'waiting_effect' });
    await task('SR-unknown', 'missing');
    const first = await repo.list([target], 'owner', query({ succeeded: 'true', pageSize: '10' }));
    const second = await repo.list([target], 'owner', query({ succeeded: 'true', pageSize: '10', page: '2' }));
    expect(first).toMatchObject({ total: 13, page: 1 });
    expect(first.items).toHaveLength(10);
    expect(second).toMatchObject({ total: 13, page: 2 });
    expect(second.items).toHaveLength(3);
    expect(new Set([...first.items, ...second.items].map(item => item.taskId)).size).toBe(13);
    expect([...first.items, ...second.items].every(item => item.taskId?.startsWith('SR-success-'))).toBe(true);
    expect(await repo.list([target], 'owner', query({ succeeded: 'true', pageSize: '10', page: '3' })))
      .toMatchObject({ total: 13, items: [] });
    const rawEffect = await repo.list([target], 'owner', query({ effect: 'recovered', pageSize: '50' }));
    expect(rawEffect.total).toBe(27);
    expect(rawEffect.items.filter(item => item.completionReason === 'user_continued')).toHaveLength(13);
    expect(await repo.list([target], 'owner', query({ succeeded: 'false' }))).toMatchObject({ total: 28 });
    expect(await repo.detail([target], 'owner', 'task:SR-yielded-0'))
      .toMatchObject({ status: 'completed', effect: 'recovered', completionReason: 'user_continued' });
  });
  it('validates the optional success category independently of raw effect filters', () => {
    expect(query({ succeeded: 'true' }).succeeded).toBe(true);
    expect(query({ succeeded: 'false' }).succeeded).toBeUndefined();
    expect(query({ effect: 'recovered' })).not.toHaveProperty('succeeded');
    for (const succeeded of ['yes', '1', true, ['true']]) expect(() => query({ succeeded })).toThrow();
  });
  it('includes pending Owner actions and terminal handoffs before pagination without changing their status', async () => {
    for (let i = 0; i < 13; i++) {
      await task('SR-owner-' + i, 'missing', 'owner', undefined,
        i % 2 ? { status: 'waiting_owner' } : { completionReason: 'owner_handoff' });
    }
    await diagnosis('normal', { decision: 'PASS', handler: 'COMPLETED' });
    for (const status of ['running', 'waiting_effect', 'failed', 'canceled']) {
      await task('SR-' + status, 'missing', 'owner', undefined, { status });
    }
    await task('SR-recovered', 'missing', 'owner', 'recovered');
    await task('SR-user-continued', 'missing', 'owner', undefined, { completionReason: 'user_continued' });
    await task('SR-other-owner', 'missing', 'other', undefined, { completionReason: 'owner_handoff' });
    const first = await repo.list([target], 'owner', query({ needsOwner: 'true', pageSize: '10' }));
    const second = await repo.list([target], 'owner', query({ needsOwner: 'true', pageSize: '10', page: '2' }));
    expect(first).toMatchObject({ total: 13, page: 1 });
    expect(first.items).toHaveLength(10);
    expect(second).toMatchObject({ total: 13, page: 2 });
    expect(second.items).toHaveLength(3);
    const items = [...first.items, ...second.items];
    expect(new Set(items.map(item => item.taskId)).size).toBe(13);
    expect(items.every(item => item.status === 'waiting_owner'
      || item.status === 'completed' && item.completionReason === 'owner_handoff')).toBe(true);
    expect(await repo.list([target], 'owner', query({ needsOwner: 'true', status: 'completed' }))).toMatchObject({ total: 7 });
    expect(await repo.list([target], 'owner', query({ needsOwner: 'true', status: 'failed' }))).toMatchObject({ total: 0 });
    expect(await repo.list([target], 'owner', query({ needsOwner: 'true', env: 'pre' }))).toMatchObject({ total: 0 });
    expect(await repo.detail([target], 'owner', 'task:SR-owner-0')).toMatchObject({ status: 'completed', completionReason: 'owner_handoff' });
  });
  it('validates the optional Owner-action filter without changing existing status semantics', () => {
    expect(query({ needsOwner: 'true' }).needsOwner).toBe(true);
    expect(query({ needsOwner: 'false' }).needsOwner).toBeUndefined();
    expect(query({ status: 'waiting_owner' })).toMatchObject({ status: 'waiting_owner' });
    for (const needsOwner of ['yes', '1', true, ['true']]) expect(() => query({ needsOwner })).toThrow();
  });
  it('keeps diagnosis-only records, distinguishes normal from missing classification, and never invents a task', async () => {
    await diagnosis('normal', { decision: 'PASS', handler: 'COMPLETED', category: null });
    await diagnosis('incomplete', { decision: 'PASS', handler: 'NOT_COMPLETED', category: null });
    await diagnosis('misclassified', { decision: 'PASS', handler: 'NOT_COMPLETED', category: '正常' });
    await diagnosis('unresolved', { decision: 'UNRESOLVED', category: null });
    const page = await repo.list([target], 'owner', query());
    expect(page.total).toBe(4);
    expect(page.items.find(item => item.diagnosisId === 'normal')).toMatchObject({ taskId: null, conclusion: '正常', status: 'not_needed', effect: null });
    expect(page.items.find(item => item.diagnosisId === 'misclassified')).toMatchObject({ conclusion: '未分类', status: 'not_created' });
    expect(page.items.find(item => item.diagnosisId === 'incomplete')).toMatchObject({ conclusion: '未分类', status: 'not_created' });
    expect(page.items.find(item => item.diagnosisId === 'unresolved')).toMatchObject({ conclusion: '未判定' });
  });
  it('keeps not-created and no-recovery-needed status filters distinct before pagination', async () => {
    await diagnosis('normal', { decision: 'PASS', handler: 'COMPLETED' });
    await diagnosis('abnormal');
    await diagnosis('unresolved', { decision: 'UNRESOLVED', category: null });
    const notCreated = await repo.list([target], 'owner', query({ status: 'not_created' }));
    expect(notCreated.total).toBe(2);
    expect(notCreated.items.map(item => item.diagnosisId).sort()).toEqual(['abnormal', 'unresolved']);
    expect(notCreated.items.every(item => item.status === 'not_created')).toBe(true);
    const notNeeded = await repo.list([target], 'owner', query({ status: 'not_needed' }));
    expect(notNeeded.total).toBe(1);
    expect(notNeeded.items[0]).toMatchObject({ diagnosisId: 'normal', status: 'not_needed' });
    expect((await repo.list([target], 'owner', query({ status: 'not_created', page: '2', pageSize: '10' })))).toMatchObject({ total: 2, items: [] });
  });
  it('filters on the stored latest effect before pagination and keeps facets independent', async () => {
    for (let i = 0; i < 13; i++) {
      await diagnosis('event-' + i, { latestEffect: 'recovered', results: [
        { task_id: 'SR-' + i, result_version: 9, effect: 'recovered' },
        { task_id: 'SR-' + i, result_version: 2, effect: 'not_recovered' },
        { task_id: 'unrelated', result_version: 20, effect: 'not_recovered' },
      ] });
      await task('SR-' + i, 'event-' + i);
    }
    await diagnosis('normal', { decision: 'PASS', handler: 'COMPLETED' });
    const page = await repo.list([target], 'owner', query({ effect: 'recovered', page: '2', pageSize: '10' }));
    expect(page).toMatchObject({ total: 13, page: 2 });
    expect(page.items).toHaveLength(3);
    expect(page.items.every(item => item.effect === 'recovered')).toBe(true);
    expect(page.conclusions).toContain('正常');
    expect((await repo.list([target], 'owner', query({ effect: 'recovered', page: '3', pageSize: '10' }))).total).toBe(13);
    const calls = vi.spyOn(db, 'query');
    await repo.list([target], 'owner', query({ conclusion: "' OR 1=1 --" }));
    expect(calls.mock.calls.some(([sql, params]) => !sql.includes("' OR 1=1 --") && params?.includes("' OR 1=1 --"))).toBe(true);
  });
  it('retains standalone tasks, separates owners, and applies diagnosis time consistently', async () => {
    await diagnosis('old', { time: 100 }); await task('SR-old', 'old');
    await diagnosis('recent', { time: 5000 });
    await diagnosis('other-owner', { owner: 'other' }); await task('SR-other', 'other-owner', 'other');
    await task('SR-orphan', 'missing');
    const page = await repo.list([target], 'owner', query({ start: '1000', end: '6000' }));
    expect(page.items.map(item => item.recordId).sort()).toEqual(['diagnosis:recent', 'task:SR-orphan']);
    expect((await repo.list([], 'owner', query())).total).toBe(0);
    expect(await repo.detail([target], 'owner', 'diagnosis:other-owner')).toBeNull();
    expect(await repo.detail([target], 'owner', 'diagnosis:recent')).toMatchObject({ diagnosisId: 'recent' });
  });
  it('keeps a diagnosis detail link valid after recovery tasks are created', async () => {
    await diagnosis('transition');
    const recordId = 'diagnosis:transition';
    expect(await repo.detail([target], 'owner', recordId)).toMatchObject({ recordId, taskId: null });
    await task('SR-first', 'transition');
    expect(await repo.detail([target], 'owner', recordId)).toMatchObject({ recordId, taskId: 'SR-first' });
    await task('SR-latest', 'transition');
    await db.exec('UPDATE ce_tasks SET gmt_create = 2 WHERE task_id = ?', ['SR-latest']);
    expect(await repo.detail([target], 'owner', recordId)).toMatchObject({ recordId, taskId: 'SR-latest' });
    expect(await repo.detail([{ ...target, entityId: 'other' }], 'other', recordId)).toBeNull();
  });
  it('checks current space access and ownership for list and detail', async () => {
    const p = { tenant: 'teamclaw', allowedTargetEnvs: ['prod'], staffId: 'owner', isAuthenticated: true, isClawInsightAdmin: false } as MonitoringPrincipal;
    const spaces = { listBots: vi.fn().mockResolvedValue([{ ...target, ownerId: 'owner', botName: 'Bot' }]) } as unknown as MonitoringSpaceSettings;
    const service = createMonitoringRecordsService(repo, spaces, { tenant: 'teamclaw', allowedTargetEnvs: ['prod'] });
    await diagnosis('event');
    expect((await service.list(p, { spaceId: '42' })).items[0].botName).toBe('Bot');
    await expect(service.list({ ...p, isAuthenticated: false }, { spaceId: '42' })).rejects.toMatchObject({ code: 'UNAUTHENTICATED' });
    vi.mocked(spaces.listBots).mockRejectedValueOnce(new Error('space denied'));
    await expect(service.detail(p, 'diagnosis:event', { spaceId: '42' })).rejects.toThrow('space denied');
    expect(() => query({ keyword: 'not-supported' })).toThrow();
  });
});


it('uses existing target/owner indexes and narrows diagnosis detail by its unique event ID', async () => {
  await diagnosis('event');
  const calls = vi.spyOn(db, 'query');
  await repo.list([target], 'owner', query());
  const [sql, params] = calls.mock.calls.find(([sql]) => sql.includes('counts.total'))!;
  const plan = await db.query<{ detail: string }>('EXPLAIN QUERY PLAN ' + sql, params);
  expect(plan.some(row => row.detail.includes('idx_monitor_diag_target'))).toBe(true);
  expect(plan.some(row => row.detail.includes('idx_records_test_owner'))).toBe(true);
  await repo.detail([target], 'owner', 'diagnosis:event');
  expect(calls.mock.calls.at(-1)![0]).toContain('d.event_id = ?');
  expect((await repo.list([target], 'owner', query({ status: 'not_created' }))).total).toBe(1);
});


it('uses reported effects consistently for legacy inline judgments, orphan tasks, details and filtered counts', async () => {
  await diagnosis('legacy-linked');
  await task('SR-legacy-linked', 'legacy-linked', 'owner', 'recovered');
  await task('SR-legacy-orphan', 'missing-diagnosis', 'owner', 'recovered');
  await diagnosis('reported-failure', { latestEffect: 'not_recovered' });
  await task('SR-reported-failure', 'reported-failure', 'owner', 'recovered');
  await diagnosis('reported-success', { latestEffect: 'recovered' });
  await task('SR-reported-success', 'reported-success', 'owner', 'not_recovered');
  const recovered = await repo.list([target], 'owner', query({ effect: 'recovered' }));
  expect(recovered.total).toBe(1);
  expect(recovered.items.map(item => item.taskId)).toEqual(['SR-reported-success']);
  const unknown = await repo.list([target], 'owner', query({ effect: 'unknown' }));
  expect(unknown.total).toBe(2);
  expect(unknown.items.map(item => item.taskId).sort()).toEqual(['SR-legacy-linked', 'SR-legacy-orphan']);
  const beyondPage = await repo.list([target], 'owner', query({ effect: 'unknown', page: '2', pageSize: '10' }));
  expect(beyondPage).toMatchObject({ total: 2, items: [] });
  for (const id of ['SR-legacy-linked', 'SR-legacy-orphan']) expect(await repo.detail([target], 'owner', 'task:' + id)).toMatchObject({ effect: 'unknown' });
  expect(await repo.detail([target], 'owner', 'task:SR-reported-failure')).toMatchObject({ effect: 'not_recovered' });
  expect(await repo.detail([target], 'owner', 'task:SR-reported-success')).toMatchObject({ effect: 'recovered' });
});

it('uses the diagnosis latest effect for all linked task rows, filters and record details', async () => {
  await diagnosis('shared', { latestEffect: 'not_intervened', results: [
    { task_id: 'SR-A', result_version: 12, effect: 'not_recovered' },
    { task_id: 'SR-B', result_version: 1, effect: 'not_intervened' },
  ] });
  for (const id of ['SR-A', 'SR-B']) await task(id, 'shared');
  const page = await repo.list([target], 'owner', query());
  expect(page.total).toBe(2);
  expect(page.items.every(item => item.effect === 'not_intervened')).toBe(true);
  expect(await repo.list([target], 'owner', query({ effect: 'not_intervened' }))).toMatchObject({ total: 2, items: page.items });
  expect(await repo.list([target], 'owner', query({ effect: 'not_recovered' }))).toMatchObject({ total: 0, items: [] });
  for (const id of ['task:SR-A', 'task:SR-B', 'diagnosis:shared']) {
    expect(await repo.detail([target], 'owner', id)).toMatchObject({ effect: 'not_intervened' });
  }
});

it('reads only the stored effect even when histories are malformed or disagree', async () => {
  await diagnosis('old', { time: 1, latestEffect: 'not_recovered' });
  await task('SR-old', 'old');
  await db.exec('UPDATE insight_monitoring_diagnose SET self_healing_results = ? WHERE event_id = ?', ['broken', 'old']);
  for (let i = 0; i < 10; i++) {
    await diagnosis('recent-' + i, { time: 100 + i, latestEffect: 'recovered' });
    await task('SR-' + i, 'recent-' + i);
  }
  const page = await repo.list([target], 'owner', query({ pageSize: '10' }));
  expect(page.total).toBe(11);
  expect(page.items).toHaveLength(10);
  expect(page.items.every(item => item.effect === 'recovered')).toBe(true);
  expect(page.conclusions).toEqual(['外部服务异常']);
  expect(await repo.list([target], 'owner', query({ pageSize: '10', page: '50' }))).toMatchObject({ total: 11, items: [] });
  expect(await repo.list([target], 'owner', query({ pageSize: '10', page: '2' })))
    .toMatchObject({ total: 11, items: [expect.objectContaining({ effect: 'not_recovered' })] });
  expect(await repo.detail([target], 'owner', 'task:SR-old')).toMatchObject({ effect: 'not_recovered' });
  expect(await repo.list([target], 'owner', query({ effect: 'not_recovered' }))).toMatchObject({ total: 1 });
});

it('preserves diagnosis-time filtering and body fallbacks through page hydration', async () => {
  await diagnosis('outside', { time: 100 }); await task('SR-outside', 'outside');
  await diagnosis('inside', { time: 2000, latestEffect: 'recovered' });
  await task('SR-inside', 'inside');
  await db.exec('UPDATE ce_tasks SET gmt_create = 100 WHERE task_id = ?', ['SR-inside']);
  await db.exec('UPDATE insight_monitoring_diagnose SET business_diagnosis = ?, system_diagnosis = ? WHERE event_id = ?', ['业务正文', '系统正文', 'inside']);
  await task('SR-orphan', 'missing');
  await db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.request.diagnosis', ?) WHERE task_id = ?", ['备'.repeat(1300), 'SR-orphan']);
  const page = await repo.list([target], 'owner', query({ start: '1000', end: '3000' }));
  expect(page.items.map(item => item.taskId)).toEqual(['SR-inside', 'SR-orphan']);
  expect(page.items.map(item => item.overview)).toEqual(['业务正文', '备'.repeat(1200)]);
  expect(await repo.detail([target], 'owner', 'task:SR-inside')).toMatchObject({ businessDiagnosis: '业务正文', systemDiagnosis: '系统正文', effect: 'recovered' });
  expect(await repo.list([target], 'owner', query({ start: '1000', end: '3000', effect: 'recovered' })))
    .toMatchObject({ total: 1, items: [expect.objectContaining({ taskId: 'SR-inside' })] });
});

it('does not attach results to simulations or mismatched targets and retains unknown exclusions', async () => {
  for (const id of ['simulation', 'pre', 'owner-mismatch', 'no-recovery', 'handoff']) {
    await diagnosis(id, { latestEffect: 'recovered' });
    await task('SR-' + id, id);
  }
  await db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.simulation', JSON('{}')) WHERE task_id = ?", ['SR-simulation']);
  await db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.request.target.env', 'pre') WHERE task_id = ?", ['SR-pre']);
  await db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.request.target.entity_id', 'other') WHERE task_id = ?", ['SR-owner-mismatch']);
  for (const [id, reason] of [['no-recovery', 'no_recovery_needed'], ['handoff', 'owner_handoff']]) {
    await db.exec('UPDATE insight_monitoring_diagnose SET self_healing_results = NULL, latest_recovery_effect = NULL WHERE event_id = ?', [id]);
    await db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.completionReason', ?) WHERE task_id = ?", [reason, 'SR-' + id]);
  }
  const page = await repo.list([target], 'owner', query());
  expect(page.items.map(item => item.recordId).sort()).toEqual([
    'diagnosis:owner-mismatch', 'diagnosis:pre', 'diagnosis:simulation', 'task:SR-handoff', 'task:SR-no-recovery', 'task:SR-simulation',
  ]);
  expect(page.items.filter(item => item.taskId).every(item => item.effect === 'unknown')).toBe(true);
  const unknown = await repo.list([target], 'owner', query({ effect: 'unknown' }));
  expect(unknown.items.map(item => item.taskId).sort()).toEqual(['SR-handoff', 'SR-simulation']);
  expect(await repo.list([target], 'owner', query({ effect: 'recovered' }))).toMatchObject({ total: 0, items: [] });
});

it('uses newly received effects without a read-side history fallback', async () => {
  await diagnosis('callback', { results: [{ task_id: 'SR-live', result_version: 1, effect: 'recovered' }] });
  await task('SR-live', 'callback');
  expect(await repo.detail([target], 'owner', 'task:SR-live')).toMatchObject({ effect: 'unknown' });
  await db.exec('UPDATE insight_monitoring_diagnose SET self_healing_results = NULL WHERE event_id = ?', ['callback']);
  const input = { event_id: 'callback', task_id: 'SR-live', result_version: 8, status: 'waiting_effect' as const,
    phase: 'observe' as const, waiting_reason: 'effect' as const, effect: 'recovered' as const, result_text: '已恢复', evidence_ids: [] };
  await appendRecoveryResult(db, input);
  await appendRecoveryResult(db, { ...input, result_version: 2, effect: 'not_recovered' });
  expect(await repo.list([target], 'owner', query({ effect: 'recovered' })))
    .toMatchObject({ total: 1, items: [expect.objectContaining({ effect: 'recovered' })] });
  expect(await repo.detail([target], 'owner', 'diagnosis:callback')).toMatchObject({ effect: 'recovered' });
});


it('keeps every matching task and suppresses only its exact diagnosis before filtering', async () => {
  await diagnosis('Event', { time: 2000, category: '已关联' });
  await diagnosis('event', { time: 2000, category: '独立诊断' });
  await task('SR-first', 'Event');
  await task('SR-second', 'Event', 'owner', undefined, { status: 'failed' });
  const page = await repo.list([target], 'owner', query({ start: '1000', end: '3000' }));
  expect(page.total).toBe(3);
  expect(page.items.map(item => item.recordId).sort()).toEqual(['diagnosis:event', 'task:SR-first', 'task:SR-second']);
  const standalone = await repo.list([target], 'owner', query({ status: 'not_created', start: '1000', end: '3000' }));
  expect(standalone).toMatchObject({ total: 1, items: [expect.objectContaining({ recordId: 'diagnosis:event' })] });
  expect(standalone.conclusions.sort()).toEqual(['已关联', '独立诊断'].sort());
  expect(await repo.list([target], 'owner', query({ status: 'failed' })))
    .toMatchObject({ total: 1, items: [expect.objectContaining({ taskId: 'SR-second' })] });
});

it('keeps distinct facets for standalone and simulated tasks using diagnosis-time fallback', async () => {
  await diagnosis('outside', { time: 100, category: '过期' });
  await task('SR-outside', 'outside');
  await diagnosis('inside', { time: 2000, category: '已关联' });
  await task('SR-inside', 'inside');
  await db.exec('UPDATE ce_tasks SET gmt_create = 100 WHERE task_id = ?', ['SR-inside']);
  await diagnosis('simulation', { time: 2000, category: '模拟诊断' });
  await task('SR-simulation', 'simulation');
  await db.exec("UPDATE ce_tasks SET config_json = JSON_SET(config_json, '$.simulation', JSON('{}')) WHERE task_id = ?", ['SR-simulation']);
  await task('SR-orphan', 'missing');
  await diagnosis('standalone', { time: 2000, category: '独立诊断' });
  await diagnosis('boundary', { time: 3000, category: '边界' });
  const page = await repo.list([target], 'owner', query({ start: '1000', end: '3000', status: 'failed' }));
  expect(page).toMatchObject({ total: 0, items: [] });
  expect(page.conclusions.sort()).toEqual(['已关联', '模拟诊断', '独立诊断', '未提供诊断'].sort());
  expect(await repo.list([target], 'owner', query({ start: '1000', end: '3000', status: 'not_created' })))
    .toMatchObject({ total: 2 });
});

it('excludes repair tasks sharing the same event from monitoring totals, filters, and detail lookup', async () => {
  await diagnosis('mixed', { latestEffect: 'recovered' });
  await task('original', 'mixed', 'owner', 'recovered');
  await task('other', 'mixed', 'owner', 'not_recovered');
  await db.exec("UPDATE ce_tasks SET task_type = 'runtime_repair' WHERE task_id = 'other'");
  expect(await repo.list([target], 'owner', query())).toMatchObject({ total: 1, items: [{ taskId: 'original' }] });
  expect(await repo.list([target], 'owner', query({ succeeded: 'true' }))).toMatchObject({ total: 1 });
  expect(await repo.detail([target], 'owner', 'task:other')).toBeNull();
});
