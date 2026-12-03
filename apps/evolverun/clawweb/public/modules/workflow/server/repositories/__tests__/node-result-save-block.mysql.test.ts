import { expect, it, vi } from 'vitest';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { blockNodeResultSave, RESULT_SAVE_BLOCK_REASON } from '../node-result-save-block.js';

const input = { flowId: 'flow', nodeId: 'node', attempt: 3, retryEpoch: 8,
  dispatchToken: 'e8370104-8583-456b-b2bd-b3b4fa206382' };

function fixture(dbType: 'mysql' | 'zdas', affectedRows = 1) {
  const connection = {
    beginTransaction: vi.fn(), commit: vi.fn(), rollback: vi.fn(), release: vi.fn(),
    query: vi.fn<(sql: string, params?: unknown[]) => Promise<unknown>>()
      .mockResolvedValueOnce([[{ workflow_id: 'wf', status: 'running', retry_epoch: '8', completed_at: null }], []])
      .mockResolvedValueOnce([[], []])
      .mockResolvedValueOnce([[{ id: '42', workflow_id: 'wf', version: '4', status: 'running', completed_at: null, error_text: null,
        system_context_json: JSON.stringify({ resultSaveDispatchToken: input.dispatchToken, resultSaveRetryEpoch: 8 }) }], []])
      .mockResolvedValueOnce([[{ system_context_json: '{"resultSaveRetryEpoch":7}' }], []])
      .mockResolvedValueOnce([{ affectedRows }, []]),
  };
  const pool = { getConnection: vi.fn(async () => connection), query: vi.fn() };
  const db = new MysqlDatabase(pool as unknown as ConstructorParameters<typeof MysqlDatabase>[0], dbType);
  return { db, pool, connection };
}

it.each(['mysql', 'zdas'] as const)('%s locks the parent, mailbox and node on the same connection before CAS and commit', async dialect => {
  const { db, pool, connection } = fixture(dialect);
  expect(await blockNodeResultSave(db, input)).toBe('applied');
  const calls = connection.query.mock.calls;
  expect(pool.getConnection).toHaveBeenCalledOnce();
  expect(pool.query).not.toHaveBeenCalled();
  expect(calls).toEqual([
    [expect.stringMatching(/FROM flow_runs\s+WHERE flow_id = \? AND BINARY flow_id = BINARY \? LIMIT 2 FOR UPDATE$/), ['flow', 'flow']],
    [expect.stringMatching(/FROM flow_retry_requests.*[\s\S]*FOR UPDATE$/), ['flow']],
    [expect.stringMatching(/BINARY node_id = BINARY \? AND attempt = \? ORDER BY id FOR UPDATE$/), ['flow', 'flow', 'node', 'node', 3]],
    [expect.stringMatching(/BINARY node_id = BINARY \? AND attempt > \? FOR UPDATE$/), ['flow', 'flow', 'node', 'node', 3]],
    [expect.stringMatching(/WHERE id = \? AND version = \? AND BINARY status = BINARY \? AND \(completed_at IS NULL OR completed_at = 0\)$/),
      [RESULT_SAVE_BLOCK_REASON, expect.any(String), 42, 4, 'running']],
  ]);
  expect(connection.beginTransaction.mock.invocationCallOrder[0]).toBeLessThan(connection.query.mock.invocationCallOrder[0]);
  expect(connection.commit.mock.invocationCallOrder[0]).toBeGreaterThan(connection.query.mock.invocationCallOrder[4]);
  expect(connection.release).toHaveBeenCalledOnce();
  expect(connection.rollback).not.toHaveBeenCalled();
});

it('returns conflict when the version CAS updates zero rows, without trying another write', async () => {
  const { db, connection } = fixture('mysql', 0);
  expect(await blockNodeResultSave(db, input)).toBe('conflict');
  expect(connection.query).toHaveBeenCalledTimes(5);
});

it('rolls back and propagates write errors instead of claiming a receipt', async () => {
  const { db, connection } = fixture('zdas');
  const error = new Error('write failed');
  connection.query.mockReset()
    .mockResolvedValueOnce([[{ workflow_id: 'wf', status: 'running', retry_epoch: 8, completed_at: null }], []])
    .mockResolvedValueOnce([[], []])
    .mockResolvedValueOnce([[{ id: 42, workflow_id: 'wf', version: 4, status: 'running', completed_at: null,
      system_context_json: JSON.stringify({ resultSaveDispatchToken: input.dispatchToken, resultSaveRetryEpoch: 8 }) }], []])
    .mockResolvedValueOnce([[], []])
    .mockRejectedValueOnce(error);
  await expect(blockNodeResultSave(db, input)).rejects.toBe(error);
  expect(connection.rollback).toHaveBeenCalledOnce();
  expect(connection.commit).not.toHaveBeenCalled();
  expect(connection.release).toHaveBeenCalledOnce();
});


it('rejects ambiguous exact parents in ZDAS instead of trusting whichever row is returned first', async () => {
  const { db, connection } = fixture('zdas');
  const active = { workflow_id: 'wf', status: 'running', retry_epoch: 8, completed_at: null };
  connection.query.mockReset().mockResolvedValueOnce([[active, { ...active, status: 'cancelled' }], []]);
  expect(await blockNodeResultSave(db, input)).toBe('conflict');
  expect(connection.query).toHaveBeenCalledTimes(1);
});
