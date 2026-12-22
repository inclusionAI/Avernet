// @vitest-environment node
import { randomUUID } from 'node:crypto';
import Database from 'better-sqlite3';
import type { Request, Response } from 'express';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SqliteDatabase, type IDatabase } from '@avernet/clawweb-shared/server/db';
import { dialectFor } from '@avernet/clawweb-shared/server/db/dialect';
import { FlowRunRepository, type RunOriginScope } from '../../repositories/flow-run-repository.js';
import { resultSaveFailureId, RESULT_SAVE_FAILURE_CODE, RESULT_SAVE_FAILURE_REASON } from '../../repositories/result-save-failure-marker.js';
import { createRunBaasRouter } from '../run-baas-routes.js';

vi.mock('@avernet/clawevolve/server/services/baas-intervention', () => ({ sendIntervention: vi.fn() }));

const scope = { workflowId: 'Workflow', originBotId: 'Bot:owner' };
const close: Array<() => Promise<void>> = [];
afterEach(async () => {
  for (const cleanup of close.splice(0)) await cleanup();
  vi.restoreAllMocks();
});

function fixture(origin: RunOriginScope = scope) {
  const raw = new Database(':memory:');
  const db = new SqliteDatabase(raw);
  close.push(() => db.close());
  // Deliberately case-insensitive columns: an ordinary SQL equality would match a different identity.
  raw.exec(`CREATE TABLE flow_runs (
    id INTEGER PRIMARY KEY, flow_id TEXT UNIQUE, workflow_id TEXT COLLATE NOCASE, workflow_title TEXT,
    parent_flow_id VARCHAR(255), root_flow_id VARCHAR(255),
    status TEXT, node_count INTEGER, succeeded_count INTEGER, failed_count INTEGER,
    total_duration_ms INTEGER, total_token_usage INTEGER, started_at INTEGER, completed_at INTEGER,
    triggered_by TEXT, identity_key TEXT, current_phase TEXT, origin_session_key TEXT, origin_session_id TEXT,
    origin_bot_id TEXT COLLATE NOCASE, state_json TEXT, user_id TEXT, plugin_version TEXT, engine TEXT, env TEXT, tag TEXT,
    workflow_version INTEGER, workflow_deploy_number INTEGER, gmt_create INTEGER, gmt_modified INTEGER,
    evolution_analysis_status TEXT
  );`);
  raw.prepare('INSERT INTO flow_runs (flow_id, workflow_id, origin_bot_id, origin_session_key, origin_session_id, gmt_modified) VALUES (?, ?, ?, ?, ?, ?)')
    .run('run', origin.workflowId, origin.originBotId, 'old-key', 'old-session', 1);
  const router = createRunBaasRouter(new FlowRunRepository(db), null, null);
  // Call the router directly so the tests do not need a listening socket.
  const patch = (body: Record<string, unknown>, authorizedRunOrigin?: RunOriginScope) =>
    new Promise<{ status: number; body: unknown }>((resolve, reject) => {
      let status = 200;
      const req = { method: 'PATCH', url: '/run/session', body } as Request;
      const res = {
        locals: { authorizedRunOrigin },
        status(code: number) { status = code; return this; },
        json(payload: unknown) { resolve({ status, body: payload }); },
      } as unknown as Response;
      router(req, res, error => reject(error ?? new Error('Session route did not respond')));
    });
  const row = () => raw.prepare('SELECT workflow_id, origin_bot_id, origin_session_key, origin_session_id, gmt_modified FROM flow_runs').get();
  // Ownership fencing writes through a distinct transaction handle, not db.exec.
  const interceptUpdate = (intercept: (exec: IDatabase['exec'], sql: string, params?: unknown[]) => ReturnType<IDatabase['exec']>) => {
    const transaction = db.transaction.bind(db);
    const update = vi.fn(intercept);
    vi.spyOn(db, 'transaction').mockImplementationOnce(write => transaction(tx => {
      const exec = tx.exec.bind(tx);
      vi.spyOn(tx, 'exec').mockImplementationOnce((sql, params) => update(exec, sql, params));
      return write(tx);
    }));
    return update;
  };
  return { raw, db, patch, row, interceptUpdate };
}

describe('BaaS run session PATCH expected origin scope', () => {
  it.each([scope.originBotId, null])('updates a matching origin (%s) and honors explicit null fields', async originBotId => {
    const expected = { ...scope, originBotId };
    const f = fixture(expected);
    expect(await f.patch({ originBotId: 'new-bot', originSessionId: null }, expected)).toEqual({
      status: 200, body: { ok: true, flowId: 'run', originBotId: 'new-bot', originSessionKey: 'old-key', originSessionId: null },
    });
    expect(f.row()).toMatchObject({ origin_bot_id: 'new-bot', origin_session_id: null });
  });

  it.each([
    [scope, { ...scope, originBotId: 'bot:owner' }],
    [scope, { ...scope, workflowId: 'workflow' }],
    [scope, { ...scope, originBotId: null }],
    [{ ...scope, originBotId: null }, { ...scope, originBotId: '' }],
  ])('denies a changed origin between the scoped read and write (%j → %j)', async (expected, changed) => {
    const f = fixture(expected);
    const update = f.interceptUpdate(async (exec, sql, params) => {
      f.raw.prepare('UPDATE flow_runs SET workflow_id = ?, origin_bot_id = ?').run(changed.workflowId, changed.originBotId);
      return exec(sql, params);
    });
    const response = await f.patch({ originSessionKey: 'new-key' }, expected);
    expect(update).toHaveBeenCalledOnce();
    expect(response).toMatchObject({ status: 403, body: { error: 'Forbidden' } });
    expect(response.body).not.toHaveProperty('originSessionKey');
    expect(f.row()).toEqual({ workflow_id: changed.workflowId, origin_bot_id: changed.originBotId,
      origin_session_key: 'old-key', origin_session_id: 'old-session', gmt_modified: 1 });
  });

  it('does not serialize a different origin that takes over after the update', async () => {
    const f = fixture();
    f.interceptUpdate(async (exec, sql, params) => {
      const result = await exec(sql, params);
      f.raw.prepare('UPDATE flow_runs SET origin_bot_id = ?, origin_session_id = ?').run('other-bot', 'other-session');
      return result;
    });
    expect(await f.patch({ originSessionKey: 'new-key' }, scope)).toEqual({
      status: 200, body: { ok: true, flowId: 'run', originBotId: scope.originBotId, originSessionKey: 'new-key', originSessionId: 'old-session' },
    });
    expect(f.row()).toMatchObject({ origin_bot_id: 'other-bot', origin_session_id: 'other-session' });
  });

  it.each(['query', 'exec'] as const)('keeps %s failures distinct from a stale scope', async operation => {
    const f = fixture();
    const error = new Error('database failure detail');
    if (operation === 'query') vi.spyOn(f.db, 'query').mockRejectedValueOnce(error);
    else f.interceptUpdate(async () => { throw error; });
    expect(await f.patch({ originSessionKey: 'new-key' }, scope)).toEqual({
      status: 500, body: { error: 'Internal Server Error', message: 'Failed to update session info' },
    });
    expect(f.row()).toMatchObject({ origin_session_key: 'old-key', gmt_modified: 1 });
  });

  it('does not update or expose session fields when audited retry owns the run', async () => {
    const f = fixture();
    f.raw.exec(`CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT);
      INSERT INTO flow_retry_requests VALUES ('run', 'v2_managed');`);
    const before = f.row();
    const response = await f.patch({ originSessionKey: 'new-key' }, scope);
    expect(response).toMatchObject({ status: 403, body: { error: 'Forbidden' } });
    expect(response.body).not.toHaveProperty('originSessionKey');
    expect(f.row()).toEqual(before);
  });

  it('does not update or expose session fields after an unconfirmed result save', async () => {
    const f = fixture();
    const attempts = [{ nodeId: 'node', attempt: 1, dispatchToken: randomUUID() }];
    f.raw.exec('ALTER TABLE flow_runs ADD COLUMN result_json TEXT');
    f.raw.prepare("UPDATE flow_runs SET status = 'failed', completed_at = 2, result_json = ? WHERE flow_id = ?")
      .run(JSON.stringify({ reason: RESULT_SAVE_FAILURE_CODE, resultSaveUnconfirmed: true, error: RESULT_SAVE_FAILURE_REASON,
        retryEpoch: 0, failureId: resultSaveFailureId('run', 0, attempts), attempts }), 'run');

    const before = f.row();
    const response = await f.patch({ originSessionKey: 'new-key' }, scope);
    expect(response).toMatchObject({ status: 403, body: { error: 'Forbidden' } });
    expect(response.body).not.toHaveProperty('originSessionKey');
    expect(response.body).not.toHaveProperty('originSessionId');
    expect(f.row()).toEqual(before);
  });

  it('preserves unscoped behavior and ignores a scope supplied in the request body', async () => {
    const f = fixture();
    expect(await f.patch({ originSessionId: 'new-id', authorizedRunOrigin: { workflowId: 'unrelated', originBotId: null } })).toEqual({
      status: 200, body: { ok: true, flowId: 'run', originBotId: scope.originBotId, originSessionKey: 'old-key', originSessionId: 'new-id' },
    });
    expect(f.row()).toMatchObject({ origin_session_id: 'new-id' });
  });

  it.each(['mysql', 'zdas'] as const)('uses a binary identity predicate with the %s dialect', async dbType => {
    const dialect = dialectFor(dbType);
    const exec = vi.fn<IDatabase['exec']>().mockResolvedValue({ affectedRows: 0 });
    const query = vi.fn<IDatabase['query']>()
      .mockResolvedValueOnce([{ flow_id: 'run' }])
      .mockResolvedValueOnce([{ result_json: null }])
      .mockResolvedValueOnce([]);
    const tx: IDatabase = { dbType, dialect, exec, query, transaction: vi.fn(), close: vi.fn() };
    const db: IDatabase = { ...tx, exec: vi.fn(), query: vi.fn(), transaction: fn => fn(tx) };
    const repo = new FlowRunRepository(db);
    expect(await repo.updateSessionInfo('run', { originSessionId: 'new-id' }, scope)).toBe(false);
    expect(query).toHaveBeenCalledTimes(3);
    expect(query).toHaveBeenNthCalledWith(1, expect.stringMatching(/FROM flow_runs\s+WHERE flow_id = \? FOR UPDATE$/), ['run']);
    expect(query).toHaveBeenNthCalledWith(2, 'SELECT result_json FROM flow_runs WHERE flow_id = ? FOR UPDATE', ['run']);
    expect(query).toHaveBeenNthCalledWith(3, expect.stringMatching(/FROM flow_retry_requests.+status = 'v2_managed'\s+LIMIT 1 FOR UPDATE$/), ['run']);
    expect(db.query).not.toHaveBeenCalled();
    expect(db.exec).not.toHaveBeenCalled();
    expect(exec).toHaveBeenCalledOnce();
    expect(exec).toHaveBeenCalledWith(
      'UPDATE flow_runs SET origin_session_id = ?, gmt_modified = ? WHERE flow_id = ? AND BINARY workflow_id = BINARY ? AND BINARY origin_bot_id = BINARY ?',
      ['new-id', expect.any(String), 'run', scope.workflowId, scope.originBotId],
    );
    expect(query.mock.invocationCallOrder[2]).toBeLessThan(exec.mock.invocationCallOrder[0]);
  });
});
