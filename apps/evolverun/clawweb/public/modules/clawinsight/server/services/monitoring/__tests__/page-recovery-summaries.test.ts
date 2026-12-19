import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { database } from './test-database.js';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { pageRecoverySummaries } from '../../../repositories/monitoring-page-recovery-summaries.js';
import { recoveryEventRemark } from '../../../repositories/repair/recovery-event-remark.js';
import { DIAGNOSIS_V4_VERSION, type DiagnosisEvent } from '../contracts.js';
import alert from '../../../fixtures/monitoring/alert.json';

let db: IDatabase;
const event = { ...alert, sessionKey: 'original-session' } as DiagnosisEvent;
const reader = { userId: event.entityId, isAdmin: false };
const target = { bot_id: event.botId, entity_id: event.entityId, engine: event.engine, env: event.env };
const request = { event_id: event.eventId, session_key: event.sessionKey, target };
const read = (actor = reader, diagnosis = event) => pageRecoverySummaries(db, [diagnosis], actor).then(map => map.get(diagnosis.eventId));
async function task(taskId: string, patch: Record<string, unknown> = {}, userId = reader.userId) {
  const config = { taskId, request, status: 'completed', phase: 'verify', artifactStorage: 2, ...patch };
  await db.exec(`INSERT INTO ce_tasks(task_type,bot_id,user_id,task_id,remark,config_json) VALUES ('session_recovery',?,?,?,?,?)`,
    [event.botId, userId, taskId, recoveryEventRemark(event.eventId), JSON.stringify(config)]);
}
beforeEach(async () => {
  db = database(':memory:');
  await db.exec('CREATE TABLE ce_tasks(id INTEGER PRIMARY KEY, task_type TEXT, bot_id TEXT, user_id TEXT, task_id TEXT, remark TEXT, config_json TEXT)');
  await db.exec('CREATE TABLE insight_monitoring_diagnose(event_id TEXT PRIMARY KEY, self_healing_results TEXT)');
});
afterEach(async () => { vi.restoreAllMocks(); await db.close(); });
it('keeps the original recovery summary when a newer repair shares the Bot and event', async () => {
  await task('original', { judgment: { effect: 'recovered' }, artifactStorage: 1 });
  await task('other', { judgment: { effect: 'not_recovered' }, artifactStorage: 1 });
  await db.exec("UPDATE ce_tasks SET task_type = 'runtime_repair' WHERE task_id = 'other'");
  expect(await read()).toMatchObject({ taskId: 'original', effect: 'recovered' });
});
it('requires both storage and task visibility; matches the OC runtime owner, environment and original event', async () => {
  const oc = { ...event, engine: 'OC', schemaVersion: DIAGNOSIS_V4_VERSION, runtimeIdentity: { BOT_ID: event.botId, OWNER_ID: 'runtime-owner' } } as DiagnosisEvent;
  const r = { ...request, target: { ...target, engine: 'OC', entity_id: 'runtime-owner' } };
  await task('private', { request: r }, 'runtime-owner');
  await task('wrong-owner', { request: { ...r, target: { ...r.target, entity_id: event.entityId } } });
  await task('wrong-env', { shared: true, request: { ...r, target: { ...r.target, env: 'other' } } });
  await task('wrong-event', { shared: true, request: { ...r, event_id: 'other' } });
  expect(await read(reader, oc)).toEqual({ kind: 'none' });
  expect(await read({ ...reader, isAdmin: true }, oc)).toMatchObject({ taskId: 'private' });
  await task('shared', { request: r, shared: true }, 'runtime-owner');
  await task('simulation', { request: r, shared: true, simulation: { batchId: 'test' } });
  expect(await read(reader, oc)).toMatchObject({ taskId: 'shared' });
  await task('wrong-storage-owner', { request: r }, 'other');
  expect(await read({ userId: 'runtime-owner', isAdmin: false }, oc)).toMatchObject({ taskId: 'shared' });
});
it('reads only the selected task and event’s highest numeric version; explicit unknown wins', async () => {
  await task('older', { artifactStorage: 1, judgment: { effect: 'recovered' } });
  expect(await read()).toMatchObject({ effect: 'recovered', effectSource: 'task' });
  await task('current', { status: 'waiting_effect' });
  const entry = { task_id: 'current', event_id: event.eventId, result_version: 12, effect: 'not_recovered' };
  await db.exec('INSERT INTO insight_monitoring_diagnose VALUES (?,?)', [event.eventId, JSON.stringify([entry,
    { ...entry, result_version: 2, effect: 'recovered' }, { ...entry, result_version: 50, task_id: 'older', effect: 'recovered' },
    { ...entry, result_version: 51, event_id: 'other', effect: 'recovered' }])]);
  expect(await read()).toMatchObject({ taskId: 'current', status: 'waiting_effect', effectSource: 'reported', effect: 'not_recovered' });
  await db.exec('UPDATE insight_monitoring_diagnose SET self_healing_results = ?', ['invalid']);
  expect(await read()).toEqual({ kind: 'unavailable' });
  await task('latest', { displayProjection: { schema: 1, effect: 'unknown' } });
  expect(await read()).toMatchObject({ taskId: 'latest', effectSource: 'task', effect: 'unknown' });
});
it.each([0, 10, 20, 50])('bounds page reads independently of the %i displayed events', async count => {
  await task('legacy');
  const query = vi.spyOn(db, 'query');
  const events = Array.from({ length: count }, (_, i) => i ? { ...event, eventId: `event-${i}` } : event);
  const results = await pageRecoverySummaries(db, events, reader);
  expect(results.size).toBe(count);
  expect(query).toHaveBeenCalledTimes(count ? 2 : 0);
  if (count) expect(results.get(event.eventId)).toMatchObject({ taskId: 'legacy', effect: 'unknown', effectSource: 'none' });
});
it('distinguishes failed reads from no visible task', async () => {
  expect(await read()).toEqual({ kind: 'none' });
  await db.exec('DROP TABLE ce_tasks');
  expect(await read()).toEqual({ kind: 'unavailable' });
});
