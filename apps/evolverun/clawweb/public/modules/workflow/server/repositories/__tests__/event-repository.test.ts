import Database from 'better-sqlite3';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { FlowEventRepository, type FlowEventRow } from '../event-repository.js';

let db: SqliteDatabase;
let repository: FlowEventRepository;
const eventIds = (rows: FlowEventRow[]) => rows.map(row => row.event_id);

beforeEach(() => {
  const raw = new Database(':memory:');
  db = new SqliteDatabase(raw);
  repository = new FlowEventRepository(db);
  raw.exec(`CREATE TABLE flow_events (event_id TEXT NOT NULL, flow_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL, event_type TEXT NOT NULL, time INTEGER NOT NULL, data_json TEXT)`);
  const insert = raw.prepare('INSERT INTO flow_events VALUES (?, ?, ?, ?, ?, ?)');
  // Seed directly to cover already-stored rows rejected by the current generic insert path.
  insert.run('other-workflow', 'other-flow', 'other-wf', 'node_failed', 100, null);
  insert.run('outside-range', 'other-flow', 'wf', 'node_failed', 90, null);
  insert.run('launch-opaque-id', 'flow', 'wf', 'RUN_RECOVERY_LAUNCH_REGISTERED', 80, '{}');
  insert.run('retry-grant-opaque-id', 'flow', 'wf', 'run_recovery_retry_granted', 70, '{}');
  insert.run('CORTEX-LAUNCH-ORIGIN:V1:mislabeled', 'flow', 'wf', 'node_started', 60, '{}');
  insert.run('cortex-retry-admitted:2:requested', 'flow', 'wf', 'node_recovery_retry_admitted', 50, '{"retryEpoch":2}');
  insert.run('cortex-retry-GRANTED:v1:mislabeled', 'flow', 'wf', 'node_failed', 40, '{}');
  insert.run('cortex-retry-granted:v1', 'flow', 'wf', 'node_succeeded', 30, '{"ordinary":true}');
  insert.run('ordinary-older', 'flow', 'wf', 'node_started', 20, null);
});

afterEach(async () => { await db.close(); });

describe('flow event read visibility', () => {
  it('hides reserved types and ID prefixes before flow pagination and leaves admission receipts visible', async () => {
    const page = await repository.findByFlowId('flow', { limit: 2 });
    expect(eventIds(page)).toEqual(['cortex-retry-admitted:2:requested', 'cortex-retry-granted:v1']);
    expect(page.map(row => row.data_json)).toEqual(['{"retryEpoch":2}', '{"ordinary":true}']);
    expect(eventIds(await repository.findByFlowId('flow', { limit: 2, offset: 2 }))).toEqual(['ordinary-older']);
  });

  it('filters the same journal namespaces before workflow time-range pagination', async () => {
    expect(eventIds(await repository.findByWorkflowAndTimeRange('wf', 30, 80, { limit: 1 })))
      .toEqual(['cortex-retry-admitted:2:requested']);
    expect(eventIds(await repository.findByWorkflowAndTimeRange('wf', 30, 80, { limit: 2, offset: 1 })))
      .toEqual(['cortex-retry-granted:v1']);
  });
});
