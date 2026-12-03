import { expect, it, vi } from 'vitest';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { registerNodeResultSaveDispatch, registerRecoveryNodeResultSaveDispatch } from '../node-result-save-dispatch.js';

const input = { flowId: 'flow', nodeId: 'node', attempt: 3, workflowId: 'wf', executorType: 'agent', retryEpoch: 8,
  dispatchToken: 'e8370104-8583-456b-b2bd-b3b4fa206382' };
const storedContext = JSON.stringify({ resultSaveDispatchToken: input.dispatchToken, resultSaveRetryEpoch: 8, resultSaveDispatchPrepared: true });
const prior = { id: '42', workflow_id: 'wf', executor_type: 'agent', version: '4', status: 'failed', completed_at: 7, error_text: null,
  system_context_json: JSON.stringify({ resultSaveRetryEpoch: 7 }) };

function fixture(dbType: 'mysql' | 'zdas', reuse: boolean, receipts: { event_id: string }[] = []) {
  const connection = {
    beginTransaction: vi.fn(), commit: vi.fn<() => Promise<void>>(), rollback: vi.fn(), release: vi.fn(),
    query: vi.fn<(sql: string, params?: unknown[]) => Promise<unknown>>()
      .mockResolvedValueOnce([[{ workflow_id: 'wf', status: 'running', retry_epoch: '8', completed_at: null }], []])
      .mockResolvedValueOnce([[], []])
      .mockResolvedValueOnce([reuse ? [prior] : [], []])
      .mockResolvedValueOnce([[{ system_context_json: '{"resultSaveRetryEpoch":7}' }], []])
      .mockResolvedValueOnce([receipts, []]),
  };
  const pool = { getConnection: vi.fn(async () => connection), query: vi.fn() };
  const db = new MysqlDatabase(pool as unknown as ConstructorParameters<typeof MysqlDatabase>[0], dbType);
  return { db, pool, connection };
}

it.each(['mysql', 'zdas'] as const)('%s locks parent and children before inserting and commits on the same connection', async dialect => {
  const { db, pool, connection } = fixture(dialect, false);
  connection.query.mockResolvedValueOnce([{ affectedRows: 1, insertId: 42 }, []]);
  expect(await registerNodeResultSaveDispatch(db, input)).toBe('applied');
  expect(pool.getConnection).toHaveBeenCalledOnce();
  expect(pool.query).not.toHaveBeenCalled();
  expect(connection.query.mock.calls).toEqual([
    [expect.stringMatching(/FROM flow_runs\s+WHERE flow_id = \? AND BINARY flow_id = BINARY \? LIMIT 2 FOR UPDATE$/), ['flow', 'flow']],
    [expect.stringMatching(/FROM flow_retry_requests[\s\S]*FOR UPDATE$/), ['flow']],
    [expect.stringMatching(/BINARY node_id = BINARY \? AND attempt = \? ORDER BY id FOR UPDATE$/), ['flow', 'flow', 'node', 'node', 3]],
    [expect.stringMatching(/BINARY node_id = BINARY \? AND attempt > \? FOR UPDATE$/), ['flow', 'flow', 'node', 'node', 3]],
    [expect.stringMatching(/FROM flow_events/), ['flow', 'node_recovery_retry_admitted', 'cortex-retry-admitted:8:%']],
    [expect.stringMatching(/^INSERT INTO node_executions /), ['flow', 'node', 3, 'wf', 'agent', null, null, null,
      null, null, null, storedContext, null, expect.any(Number), expect.any(String), expect.any(String)]],
  ]);
  expect(connection.beginTransaction.mock.invocationCallOrder[0]).toBeLessThan(connection.query.mock.invocationCallOrder[0]);
  expect(connection.commit.mock.invocationCallOrder[0]).toBeGreaterThan(connection.query.mock.invocationCallOrder[5]);
  expect(connection.rollback).not.toHaveBeenCalled();
  expect(connection.release).toHaveBeenCalledOnce();
});

it.each([0, 1])('reuses an older generation only through a version CAS (%s matches)', async affectedRows => {
  const { db, connection } = fixture('zdas', true);
  connection.query.mockResolvedValueOnce([{ affectedRows }, []]);
  expect(await registerNodeResultSaveDispatch(db, input)).toBe(affectedRows ? 'applied' : 'conflict');
  expect(connection.query).toHaveBeenCalledTimes(6);
  expect(connection.query).toHaveBeenLastCalledWith(expect.stringMatching(/version = version \+ 1 WHERE id = \? AND version = \?$/),
    ['agent', null, null, null, null, null, null, storedContext, null, expect.any(Number), expect.any(String), 42, 4]);
});

it.each(['write', 'commit'])('does not return an applied receipt after a %s failure', async stage => {
  const { db, connection } = fixture('zdas', false);
  const error = new Error('persistence failed');
  if (stage === 'write') connection.query.mockRejectedValueOnce(error);
  else {
    connection.query.mockResolvedValueOnce([{ affectedRows: 1, insertId: 42 }, []]);
    connection.commit.mockRejectedValueOnce(error);
  }
  await expect(registerNodeResultSaveDispatch(db, input)).rejects.toBe(error);
  expect(connection.rollback).toHaveBeenCalledOnce();
  expect(connection.release).toHaveBeenCalledOnce();
});

it.each([false, true])('refuses an admitted epoch on the legacy writer (existing tuple: %s)', async reuse => {
  const { db, connection } = fixture('zdas', reuse, [{ event_id: 'cortex-retry-admitted:8:request' }]);
  expect(await registerNodeResultSaveDispatch(db, input)).toBe('conflict');
  expect(connection.query).toHaveBeenLastCalledWith(expect.stringMatching(/FROM flow_events/),
    ['flow', 'node_recovery_retry_admitted', 'cortex-retry-admitted:8:%']);
  expect(connection.query.mock.calls.some(([sql]) => /^(?:INSERT|UPDATE)/.test(sql))).toBe(false);
});

it.each(['mysql', 'zdas'] as const)('%s appends a receipt-backed generation only through the versioned writer', async dialect => {
  const { db, connection } = fixture(dialect, true);
  // Give the previous row explicit token proof as well as the older epoch.
  connection.query.mockReset()
    .mockResolvedValueOnce([[{ workflow_id: 'wf', status: 'running', retry_epoch: '8', completed_at: null }], []])
    .mockResolvedValueOnce([[], []])
    .mockResolvedValueOnce([[{ ...prior, system_context_json: JSON.stringify({ resultSaveRetryEpoch: 7, resultSaveDispatchToken: 'previous-token' }) }], []])
    .mockResolvedValueOnce([[], []])
    .mockResolvedValueOnce([[{ event_id: 'cortex-retry-admitted:8:request', node_id: 'node',
      data_json: JSON.stringify({ retryEpoch: 8, requestId: 'request', priorNodeExecutionId: '42' }) }], []])
    .mockResolvedValueOnce([{ affectedRows: 1, insertId: 43 }, []]);
  expect(await registerRecoveryNodeResultSaveDispatch(db, input)).toBe('applied');
  expect(connection.query.mock.calls.at(-2)).toEqual([expect.stringMatching(/FROM flow_events[\s\S]*FOR UPDATE$/),
    ['flow', 'flow', 'wf', 'node_recovery_retry_admitted', 'cortex-retry-admitted:8:%']]);
  expect(connection.query).toHaveBeenLastCalledWith(expect.stringMatching(/^INSERT INTO node_executions /), expect.any(Array));
  expect(connection.query.mock.calls.some(([sql]) => sql.startsWith('UPDATE'))).toBe(false);
  expect(connection.commit).toHaveBeenCalledOnce();
});
