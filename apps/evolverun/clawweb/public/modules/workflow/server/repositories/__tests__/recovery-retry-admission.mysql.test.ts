import { expect, it, vi } from 'vitest';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { MysqlDatabase } from '@avernet/clawweb-shared/server/db/mysql-database';
import { resumeWithCheckpoint } from '../flow-run-retry-checkpoint.js';
import { FENCED_RETRY_PROTOCOL } from '../recovery-result-save-reservation.js';

const recovery = { requestId: 'request', nodeId: 'node' };
const checkpoint = JSON.stringify({ retryEpoch: 1, recoveryRetryRequestId: recovery.requestId, recoveryRetryProtocol: FENCED_RETRY_PROTOCOL });
const failedRun = { status: 'failed', retry_epoch: 0, workflow_id: 'workflow', state_json: null,
  params_json: null, completed_at: 30 };
const priorNode = { id: '42', workflow_id: 'workflow', attempt: '1', version: '3',
  system_context_json: '{"resultSaveRetryEpoch":0,"resultSaveDispatchToken":"prior"}' };

it.each(['mysql', 'zdas'] as const)('%s locks selected history and refuses a unique tuple key before writing', async dbType => {
  const connection = {
    beginTransaction: vi.fn(), commit: vi.fn(), rollback: vi.fn(), release: vi.fn(),
    query: vi.fn<(sql: string, params: unknown[]) => Promise<unknown>>()
      .mockResolvedValueOnce([[failedRun], []])
      .mockResolvedValueOnce([[{ result_json: null }], []])
      .mockResolvedValueOnce([[], []])
      .mockResolvedValueOnce([[{ result_json: null }], []])
      .mockResolvedValueOnce([[priorNode], []])
      .mockResolvedValueOnce([['attempt', 'flow_id', 'node_id'].map(column_name => ({ index_name: 'legacy_tuple', column_name })), []]),
  };
  const pool = { getConnection: vi.fn(async () => connection), query: vi.fn() };
  const db = new MysqlDatabase(pool as unknown as ConstructorParameters<typeof MysqlDatabase>[0], dbType);

  const authorize = vi.fn(async () => true);
  expect(await resumeWithCheckpoint(db, 'flow', 1, checkpoint, recovery, authorize)).toBe('conflict');
  expect(authorize).not.toHaveBeenCalled();
  expect(pool.query).not.toHaveBeenCalled();
  expect(connection.query.mock.calls).toEqual([
    [expect.stringMatching(/FROM flow_runs\s+WHERE flow_id = \? AND BINARY flow_id = BINARY \? FOR UPDATE$/), ['flow', 'flow']],
    [expect.stringMatching(/SELECT result_json FROM flow_runs.*FOR UPDATE$/), ['flow']],
    [expect.stringMatching(/FROM flow_retry_requests[\s\S]*FOR UPDATE$/), ['flow']],
    [expect.stringMatching(/SELECT result_json FROM flow_runs.*FOR UPDATE$/), ['flow']],
    [expect.stringMatching(/FROM node_executions\s+WHERE flow_id = \? AND BINARY flow_id = BINARY \? AND node_id = \? AND BINARY node_id = BINARY \? ORDER BY id FOR UPDATE$/),
      ['flow', 'flow', 'node', 'node']],
    [expect.stringContaining('FROM information_schema.STATISTICS'), ['node_executions']],
  ]);
  expect(connection.commit).toHaveBeenCalledOnce();
  expect(connection.rollback).not.toHaveBeenCalled();
  expect(connection.release).toHaveBeenCalledOnce();
});

for (const dbType of ['mysql', 'zdas'] as const) {
  it.each([
    { eligible: [{ 1: 1 }], expected: 'not_admitted' },
    { eligible: [], expected: 'conflict' },
  ])(`${dbType} verifies previous-epoch eligibility while locked before returning $expected`, async ({ eligible, expected }) => {
    const connection = {
      beginTransaction: vi.fn(), commit: vi.fn(), rollback: vi.fn(), release: vi.fn(),
      query: vi.fn<(sql: string, params: unknown[]) => Promise<unknown>>()
        .mockResolvedValueOnce([[failedRun], []])
        .mockResolvedValueOnce([[{ result_json: null }], []])
        .mockResolvedValueOnce([[], []])
        .mockResolvedValueOnce([[{ result_json: null }], []])
        .mockResolvedValueOnce([[priorNode], []])
        .mockResolvedValueOnce([[], []])
        .mockResolvedValueOnce([eligible, []])
        .mockResolvedValueOnce([[], []]),
    };
    const pool = { getConnection: vi.fn(async () => connection), query: vi.fn() };
    const db = new MysqlDatabase(pool as unknown as ConstructorParameters<typeof MysqlDatabase>[0], dbType);
    const authorize = vi.fn(async (tx: IDatabase, selector: unknown) => {
      expect(tx).not.toBe(db);
      expect(selector).toEqual({ flowId: 'flow', epoch: 1, ...recovery });
      expect(connection.beginTransaction).toHaveBeenCalledOnce();
      expect(connection.commit).not.toHaveBeenCalled();
      expect(connection.query).toHaveBeenCalledTimes(6);
      return false;
    });

    expect(await resumeWithCheckpoint(db, 'flow', 1, checkpoint, recovery, authorize)).toBe(expected);
    expect(authorize).toHaveBeenCalledOnce();
    expect(pool.query).not.toHaveBeenCalled();
    expect(connection.query.mock.calls[6]).toEqual([
      expect.stringMatching(/SELECT 1 FROM flow_runs[\s\S]+parent_flow_id IS NULL[\s\S]+ORDER BY started_at DESC, id DESC LIMIT 1 FOR UPDATE\) = BINARY \? LIMIT 1 FOR UPDATE$/),
      ['flow', 'flow', 0, 'failed', 0, 'workflow', 30, 'flow', 'workflow', 'node', 'failed'],
    ]);
    expect(connection.query).toHaveBeenCalledTimes(eligible.length ? 8 : 7);
    expect(connection.query.mock.calls.every(([sql]) => /^SELECT\s/.test(sql))).toBe(true);
    expect(connection.commit).toHaveBeenCalledOnce();
    expect(connection.rollback).not.toHaveBeenCalled();
  });
}
