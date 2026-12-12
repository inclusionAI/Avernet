import Database from 'better-sqlite3';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db/sqlite-database';
import { migrationsV37To74 } from '@avernet/clawweb-shared/server/schema-v37-74';
import { CallbackCompensationRepository } from '../callback-compensation-repository.js';
import type { BatchItemDto } from '../../services/callback-compensation/types.js';

let raw: Database.Database;
let db: SqliteDatabase;
let repo: CallbackCompensationRepository;
const callbackUrl = new URL('https://receiver.example.test');
callbackUrl.username = 'fixture';
callbackUrl.password = 'fixture';
callbackUrl.pathname = 'fixture';
callbackUrl.searchParams.set('token', 'fixture');
callbackUrl.hash = 'fixture';
const metadata = {
  workflowId: 'wf', flowId: 'flow-1', configId: 'callback-1', configName: 'Receiver',
  url: callbackUrl.toString(),
  notifyEvent: 'workflow_succeeded' as const,
};
const received: BatchItemDto = {
  itemId: 'item-1', flowId: metadata.flowId, state: 'received', httpStatus: 200,
  reason: 'HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION', auditPending: false,
};
beforeEach(() => {
  raw = new Database(':memory:');
  db = new SqliteDatabase(raw);
  for (const sql of migrationsV37To74.find(m => m.version === 69)!.sql) raw.exec(sql);
  raw.exec("ALTER TABLE http_callback_logs ADD COLUMN callback_source TEXT NOT NULL DEFAULT 'workflow-level'");
  repo = new CallbackCompensationRepository(db);
});
afterEach(async () => { await db.close(); });

describe('callback compensation audit outcome and privacy', () => {
  it.each([
    { item: received, status: 'delivered', error: null },
    { item: { ...received, state: 'unknown' as const, httpStatus: 503, reason: 'HTTP_OUTCOME_UNKNOWN' },
      status: 'unknown', error: 'HTTP_OUTCOME_UNKNOWN' },
    { item: { ...received, state: 'unknown' as const, httpStatus: undefined, reason: 'HTTP_OUTCOME_UNKNOWN' },
      status: 'unknown', error: 'HTTP_OUTCOME_UNKNOWN' },
  ])('records $item.state / HTTP $item.httpStatus with error=$error and redacted details', async ({ item, status, error }) => {
    await repo.recordAttempt(metadata, item);
    const rows = raw.prepare('SELECT * FROM http_callback_logs').all();
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({
      flow_id: metadata.flowId, workflow_id: metadata.workflowId, config_id: metadata.configId,
      config_name: metadata.configName, notify_event: metadata.notifyEvent,
      callback_url: 'https://receiver.example.test', callback_source: 'workflow-level',
      node_id: null, attempt: 1, max_attempts: 1, status, error_message: error,
      response_status_code: item.httpStatus ?? null,
      request_body: null, request_headers: null, response_body: null, duration_ms: null,
    });
    expect(JSON.stringify(rows)).not.toContain('fixture');
    expect(received.reason).toBe('HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION');
  });

  it.each([
    { action: "RAISE(ABORT, 'audit unavailable')", error: 'audit unavailable' },
    { action: 'RAISE(IGNORE)', error: 'Callback audit insert was not confirmed' },
  ])('rejects an unconfirmed audit insert: $action', async ({ action, error }) => {
    raw.exec(`CREATE TRIGGER fail_audit BEFORE INSERT ON http_callback_logs BEGIN SELECT ${action}; END`);
    await expect(repo.recordAttempt(metadata, received)).rejects.toThrow(error);
    expect(raw.prepare('SELECT COUNT(*) AS n FROM http_callback_logs').get()).toEqual({ n: 0 });
  });
});
