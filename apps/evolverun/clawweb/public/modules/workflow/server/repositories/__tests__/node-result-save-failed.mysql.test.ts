import { expect, it, vi } from 'vitest';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { failNodeResultSave } from '../node-result-save-failed.js';
import { RESULT_SAVE_FAILURE_REASON, resultSaveFailureId } from '../result-save-failure-marker.js';

const a = { nodeId: 'a', attempt: 1, dispatchToken: 'e8370104-8583-456b-b2bd-b3b4fa206382' };
const b = { nodeId: 'b', attempt: 2, dispatchToken: 'ba2098bb-9175-4268-9bed-8bf1fb2f907f' };
const input = { flowId: 'flow', retryEpoch: 8, ...b, targets: [b, a] };
const context = (t: typeof a) => JSON.stringify({ resultSaveDispatchToken: t.dispatchToken, resultSaveRetryEpoch: 8 });
const node = (t: typeof a, id: number) => ({ id: `${id}`, workflow_id: 'wf', status: 'running', version: '4',
  completed_at: null, error_text: null, system_context_json: context(t) });

function fixture(dbType: 'mysql' | 'zdas') {
  const connection = {
    beginTransaction: vi.fn(), commit: vi.fn<() => Promise<void>>(), rollback: vi.fn(), release: vi.fn(),
    query: vi.fn<(sql: string, params?: unknown[]) => Promise<unknown>>()
      .mockResolvedValueOnce([[{ workflow_id: 'wf', status: 'running', retry_epoch: '8', completed_at: null, result_json: null }], []])
      .mockResolvedValueOnce([[], []])
      .mockResolvedValueOnce([[node(a, 41)], []])
      .mockResolvedValueOnce([[{ system_context_json: '{"resultSaveRetryEpoch":7}' }], []])
      .mockResolvedValueOnce([[node(b, 42)], []])
      .mockResolvedValueOnce([[], []]),
  };
  const pool = { getConnection: vi.fn(async () => connection), query: vi.fn() };
  const db = new MysqlDatabase(pool as unknown as ConstructorParameters<typeof MysqlDatabase>[0], dbType);
  return { db, pool, connection };
}

it.each(['mysql', 'zdas'] as const)('%s locks parent and sorted exact siblings, then CASes both and the parent on one connection', async dialect => {
  const { db, pool, connection } = fixture(dialect);
  for (let i = 0; i < 3; i++) connection.query.mockResolvedValueOnce([{ affectedRows: 1 }, []]);
  connection.query.mockResolvedValueOnce([[], []]);
  expect(await failNodeResultSave(db, input)).toBe('applied');
  expect(pool.getConnection).toHaveBeenCalledOnce();
  expect(pool.query).not.toHaveBeenCalled();
  const calls = connection.query.mock.calls;
  expect(calls.slice(0, 6)).toEqual([
    [expect.stringMatching(/FROM flow_runs[\s\S]*LIMIT 2 FOR UPDATE$/), ['flow', 'flow']],
    [expect.stringMatching(/FROM flow_retry_requests[\s\S]*FOR UPDATE$/), ['flow']],
    [expect.stringMatching(/attempt = \? LIMIT 2 FOR UPDATE$/), ['flow', 'flow', 'a', 'a', 1]],
    [expect.stringMatching(/attempt > \? FOR UPDATE$/), ['flow', 'flow', 'a', 'a', 1]],
    [expect.stringMatching(/attempt = \? LIMIT 2 FOR UPDATE$/), ['flow', 'flow', 'b', 'b', 2]],
    [expect.stringMatching(/attempt > \? FOR UPDATE$/), ['flow', 'flow', 'b', 'b', 2]],
  ]);
  const completedAt = calls[6]![1]![1];
  const modifiedAt = calls[6]![1]![2];
  expect(completedAt).toEqual(expect.any(Number)); expect(modifiedAt).toEqual(expect.any(String));
  expect(calls.slice(6)).toEqual([
    [expect.stringMatching(/UPDATE node_executions[\s\S]*WHERE id = \? AND version = \?/),
      [RESULT_SAVE_FAILURE_REASON, completedAt, modifiedAt, 41, 4, 'flow', 'a', 1, 'wf', 'running', context(a)]],
    [expect.stringMatching(/UPDATE node_executions[\s\S]*WHERE id = \? AND version = \?/),
      [RESULT_SAVE_FAILURE_REASON, completedAt, modifiedAt, 42, 4, 'flow', 'b', 2, 'wf', 'running', context(b)]],
    [expect.stringMatching(/UPDATE flow_runs SET status = 'failed'[\s\S]*COALESCE\(retry_epoch, 0\) = \? AND completed_at IS NULL$/),
      [JSON.stringify({ reason: 'result_save_failed', resultSaveUnconfirmed: true, error: RESULT_SAVE_FAILURE_REASON, retryEpoch: 8,
        failureId: resultSaveFailureId('flow', 8, [a,b]), attempts: [a,b] }), completedAt, 2, modifiedAt, 'flow', 'flow', 'wf', 'running', 8]],
    [expect.stringMatching(/FROM approval_cards c\s+WHERE c\.flow_id = \?[\s\S]*FOR UPDATE$/), ['flow']],
  ]);
  expect(connection.beginTransaction.mock.invocationCallOrder[0]).toBeLessThan(connection.query.mock.invocationCallOrder[0]);
  expect(connection.commit.mock.invocationCallOrder[0]).toBeGreaterThan(connection.query.mock.invocationCallOrder[9]);
  expect(connection.rollback).not.toHaveBeenCalled();
  expect(connection.release).toHaveBeenCalledOnce();
});

it.each([1, 2])('rolls back prior writes when mutation %s has zero CAS matches', async write => {
  const { db, connection } = fixture('zdas');
  for (let i = 0; i <= write; i++) connection.query.mockResolvedValueOnce([{ affectedRows: i === write ? 0 : 1 }, []]);
  expect(await failNodeResultSave(db, input)).toBe('conflict');
  expect(connection.query).toHaveBeenCalledTimes(7 + write);
  expect(connection.rollback).toHaveBeenCalledOnce();
  expect(connection.commit).not.toHaveBeenCalled();
  expect(connection.release).toHaveBeenCalledOnce();
});

it('never reports applied if the atomic commit fails', async () => {
  const { db, connection } = fixture('mysql');
  for (let i = 0; i < 3; i++) connection.query.mockResolvedValueOnce([{ affectedRows: 1 }, []]);
  connection.query.mockResolvedValueOnce([[], []]);
  const error = new Error('commit failed');
  connection.commit.mockRejectedValueOnce(error);
  await expect(failNodeResultSave(db, input)).rejects.toBe(error);
  expect(connection.rollback).toHaveBeenCalledOnce();
  expect(connection.release).toHaveBeenCalledOnce();
});
