import { createSecretKey } from 'node:crypto';
import Database from 'better-sqlite3';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { insertRunRecoveryLaunchEvidence, isReservedRecoveryLaunchEvent, readRunRecoveryLaunchEvidence } from '../run-recovery-launch-evidence.js';

const run = { id: 101, flow_id: 'failed-run', workflow_id: 'workflow' };
const digest = 'a'.repeat(64);
const key = createSecretKey(Buffer.alloc(32, 1));
const otherKey = createSecretKey(Buffer.alloc(32, 2));
let db: SqliteDatabase;

beforeEach(async () => {
  db = new SqliteDatabase(new Database(':memory:'));
  await db.exec(`CREATE TABLE flow_events (event_id TEXT PRIMARY KEY, flow_id TEXT, workflow_id TEXT,
    node_id TEXT, event_type TEXT, time INT, data_json TEXT, gmt_create TEXT, gmt_modified TEXT)`);
});
afterEach(async () => { await db.close(); });

it('does not fall back to a legacy journal and does not change legacy readers', async () => {
  expect(await readRunRecoveryLaunchEvidence(db, run, key, { rejectInvalid: true })).toBeNull();
  await insertRunRecoveryLaunchEvidence(db, run, digest);
  expect(await readRunRecoveryLaunchEvidence(db, run, key)).toBeNull();
  expect(await readRunRecoveryLaunchEvidence(db, run)).toBe(digest);
  await insertRunRecoveryLaunchEvidence(db, run, digest, key);
  const [event] = await db.query<{ event_id: string; event_type: string }>("SELECT event_id, event_type FROM flow_events WHERE event_id LIKE '%:auth:%'");
  expect(isReservedRecoveryLaunchEvent(event.event_id, event.event_type)).toBe(true);
  expect(await readRunRecoveryLaunchEvidence(db, run, key)).toBe(digest);
  expect(await readRunRecoveryLaunchEvidence(db, run, otherKey)).toBeNull();
  await expect(readRunRecoveryLaunchEvidence(db, run, otherKey, { rejectInvalid: true })).rejects.toMatchObject({ code: 'invalid_source' });
  expect(await readRunRecoveryLaunchEvidence(db, { ...run, id: 102 }, key)).toBeNull();
});

it('rejects edits and copied authenticated payloads even when the event locator matches', async () => {
  await insertRunRecoveryLaunchEvidence(db, run, digest, key);
  const copy = { ...run, id: 202, flow_id: 'another-run' };
  await insertRunRecoveryLaunchEvidence(db, copy, digest, key);
  const [event] = await db.query<{ data_json: string }>('SELECT data_json FROM flow_events WHERE flow_id=?', [run.flow_id]);
  const original = JSON.parse(event.data_json);
  await db.exec('UPDATE flow_events SET data_json=? WHERE flow_id=?', [JSON.stringify({ ...original, digest: 'b'.repeat(64) }), run.flow_id]);
  await db.exec('UPDATE flow_events SET data_json=? WHERE flow_id=?', [event.data_json, copy.flow_id]);
  expect(await readRunRecoveryLaunchEvidence(db, run, key)).toBeNull();
  expect(await readRunRecoveryLaunchEvidence(db, copy, key)).toBeNull();
  for (const subject of [run, copy]) {
    await expect(readRunRecoveryLaunchEvidence(db, subject, key, { rejectInvalid: true })).rejects.toMatchObject({ code: 'invalid_source' });
  }
});
