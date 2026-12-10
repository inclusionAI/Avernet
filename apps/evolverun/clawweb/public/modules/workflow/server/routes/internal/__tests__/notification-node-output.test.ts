// @vitest-environment node
import type { Server } from 'node:http';
import express from 'express';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { sqliteDialect } from '@avernet/clawweb-shared/server/db/dialect';
import { notificationIdFor, notificationTargetKey, type WorkflowNotification } from '../../../contracts/notifications.js';
import { NodeExecutionRepository } from '../../../repositories/node-execution-repository.js';
import { createRunsRouter } from '../../runs.js';
import { createInternalNodeExecutionsRouter } from '../node-executions.js';

let server: Server | undefined;
afterEach(async () => {
  if (server) await new Promise<void>((resolve, reject) => {
    server!.close(error => error ? reject(error) : resolve());
    server!.closeAllConnections();
  });
  server = undefined;
  vi.restoreAllMocks();
});

async function fixture() {
  let row: Record<string, unknown> | undefined;
  // Recording database: no DDL, notification tables, events, or outbox exist.
  const exec = vi.fn(async (sql: string, params: unknown[]) => {
    if (sql.startsWith('INSERT INTO node_executions')) {
      row = { id: 1, flow_id: params[0], workflow_id: params[1], node_id: params[2],
        executor_type: params[3], status: params[4], attempt: params[5], output_json: params[7] };
    } else if (sql.startsWith('UPDATE node_executions SET status')) {
      row = { ...row, status: params[0], output_json: params[1] };
    } else {
      throw new Error(`Unexpected write: ${sql}`);
    }
    return { affectedRows: 1, insertId: 1 };
  });
  const query = vi.fn(async (sql: string) => {
    if (sql.startsWith('SELECT flow_id FROM flow_runs') || sql.startsWith('SELECT 1 FROM flow_retry_requests')) return [];
    if (sql.startsWith('SELECT * FROM node_executions') || /^SELECT id, flow_id, node_id, workflow_id, status, completed_at, error_text,/.test(sql)) return row ? [row] : [];
    throw new Error(`Unexpected read: ${sql}`);
  });
  const db = { dbType: 'sqlite', dialect: sqliteDialect, exec, query,
    transaction: async <T>(fn: (tx: IDatabase) => Promise<T>) => fn(db),
  } as unknown as IDatabase;
  const repository = new NodeExecutionRepository(db);
  const app = express();
  app.use(express.json());
  app.use('/api/internal/node-executions', createInternalNodeExecutionsRouter(repository));
  app.use('/api/runs', createRunsRouter(null, repository, null, null, null));
  await new Promise<void>(resolve => { server = app.listen(0, '127.0.0.1', resolve); });
  const base = `http://127.0.0.1:${(server!.address() as { port: number }).port}`;
  const write = (path: string, method: string, body: unknown) => fetch(base + path, {
    method, headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  return { base, exec, query, write };
}

function notification(outcome: 'accepted' | 'unknown'): WorkflowNotification {
  return {
    notificationId: notificationIdFor('flow', 'notify'), flowId: 'flow', nodeId: 'notify', workflowId: 'workflow',
    createdAt: 1_800_000_000_000,
    snapshot: { schemaVersion: 1, title: 'Rendered title', content: 'body'.repeat(4000),
      recipients: [{ targetType: 'user', targetId: '000123', name: 'Recipient' }] },
    deliveries: [{ targetKey: notificationTargetKey('user', '000123'), targetType: 'user', targetId: '000123',
      targetName: 'Recipient', status: outcome, attemptId: 'attempt-1', updatedAt: 1_800_000_000_001,
      receipt: { outcome, attemptId: 'attempt-1', ...(outcome === 'accepted' ? { httpStatus: 200 } : { errorKind: 'transport_unconfirmed' }) } }],
  };
}

describe('notification uses the ordinary node execution record', () => {
  it.each(['accepted', 'unknown'] as const)('writes and reads the full %s DTO only through node_executions', async outcome => {
    const f = await fixture();
    const started = await f.write('/api/internal/node-executions', 'POST', {
      flow_id: 'flow', workflow_id: 'workflow', node_id: 'notify', executor_type: 'notification', status: 'running', attempt: 1,
    });
    expect(started.status).toBe(201);
    const dto = notification(outcome);
    const result = { notification: dto };
    const status = outcome === 'accepted' ? 'completed' : 'failed';
    const completed = await f.write('/api/internal/node-executions/flow/notify/1/completion', 'PUT', {
      status, output_json: JSON.stringify(result), completed_at: 1_800_000_001,
    });
    expect(completed.status).toBe(200);
    const read = await fetch(f.base + '/api/runs/flow/nodes?full=true');
    expect(read.status).toBe(200);
    const rows = await read.json();
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ executor_type: 'notification', status });
    expect(JSON.parse(rows[0].output_json).notification).toEqual(dto);
    expect(f.exec).toHaveBeenCalledTimes(2);
    expect(f.exec.mock.calls[0][0]).toMatch(/^INSERT INTO node_executions /);
    expect(f.exec.mock.calls[1][0]).toMatch(/^UPDATE node_executions SET /);
    expect(f.exec.mock.calls[1][1][1]).toBe(JSON.stringify(result));
    expect(f.query).toHaveBeenCalledWith(expect.stringContaining('SELECT * FROM node_executions'), ['flow', 500, 0]);
    expect(f.query.mock.calls.every(([sql]) => !/workflow_notifications|notification_deliveries/.test(sql))).toBe(true);
  });

  it('does not report success when the ordinary node execution write fails', async () => {
    const f = await fixture();
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    f.exec.mockRejectedValueOnce(new Error('Database write failed'));
    const response = await f.write('/api/internal/node-executions', 'POST', {
      flow_id: 'flow', workflow_id: 'workflow', node_id: 'notify', executor_type: 'notification',
      status: 'completed', output_json: JSON.stringify({ notification: notification('accepted') }),
    });
    expect(response.status).toBe(500);
    expect(await response.json()).toMatchObject({ success: false });
    expect(f.exec).toHaveBeenCalledOnce();
    expect(f.query.mock.calls.every(([sql]) => !/workflow_notifications|notification_deliveries/.test(sql))).toBe(true);
  });
});
