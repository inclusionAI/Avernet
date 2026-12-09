import { randomUUID } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { NodeExecutionRepository } from '../node-execution-repository.js';
import { RESULT_SAVE_BLOCK_REASON } from '../node-result-save-block.js';

const [token, otherToken] = [randomUUID().replace(/^./, 'e'), randomUUID().replace(/^./, 'b')];
const context = JSON.stringify({ resultSaveDispatchToken: token, preserve: { source: 'executor' } });
const input = { flowId: 'flow-1', nodeId: 'node-1', attempt: 2, retryEpoch: 0, dispatchToken: token };
let raw: Database.Database;
let db: SqliteDatabase;
let repo: NodeExecutionRepository;

function insertNode(nodeId: string, attempt: number, systemContext = context, status = 'running') {
  raw.prepare(`INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, system_context_json, status, version,
    input_json, output_json, token_usage_json, error_text, duration_ms, gmt_modified)
    VALUES (?, 'workflow-1', ?, ?, ?, ?, 5, '{"a":1}', '{"saved":true}', '{"tokens":12}', 'prior note', 123, 1)`)
    .run(input.flowId, nodeId, attempt, systemContext, status);
}
const nodes = () => raw.prepare('SELECT * FROM node_executions ORDER BY id').all() as Record<string, unknown>[];
const parent = () => raw.prepare('SELECT * FROM flow_runs').get();
function gate() {
  let open!: () => void;
  const promise = new Promise<void>(resolve => { open = resolve; });
  return { promise, open };
}

beforeEach(() => {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw); repo = new NodeExecutionRepository(db);
  // NOCASE models an installation with broader lookup collation than the wire identity.
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT, status TEXT, retry_epoch INTEGER, completed_at INTEGER);
    CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT);
    CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE, node_id TEXT COLLATE NOCASE,
      workflow_id TEXT, attempt INTEGER, status TEXT, version INTEGER, completed_at INTEGER, error_text TEXT, system_context_json TEXT,
      input_json TEXT, output_json TEXT, token_usage_json TEXT, duration_ms INTEGER, gmt_modified INTEGER);
    INSERT INTO flow_runs VALUES ('flow-1', 'workflow-1', 'running', 0, NULL);`);
  insertNode(input.nodeId, input.attempt);
});
afterEach(async () => { await db.close(); });

it.each([['running', 0], ['waiting', null], ['blocked', 4]] as const)(
  'blocks an exact running projection for a %s parent at epoch %s and changes only four fields', async (status, epoch) => {
    raw.prepare('UPDATE flow_runs SET status = ?, retry_epoch = ?').run(status, epoch);
    raw.exec('DELETE FROM node_executions');
    insertNode('sibling', input.attempt, JSON.stringify({ resultSaveDispatchToken: otherToken }));
    insertNode(input.nodeId, 1, JSON.stringify({ resultSaveDispatchToken: otherToken }));
    const dispatchContext = epoch ? JSON.stringify({ ...JSON.parse(context), resultSaveRetryEpoch: epoch }) : context;
    insertNode(input.nodeId, input.attempt, dispatchContext);
    const before = nodes(); const beforeParent = parent();
    const request = { ...input, retryEpoch: epoch ?? 0 };
    expect(await repo.blockResultSave(request)).toBe('applied');
    const after = nodes();
    expect(after).toEqual([before[0], before[1], { ...before[2], status: 'blocked', error_text: RESULT_SAVE_BLOCK_REASON,
      version: 6, gmt_modified: expect.any(Number) }]);
    expect(after[2].gmt_modified).not.toBe(before[2].gmt_modified);
    expect(parent()).toEqual(beforeParent);
    // Replays are a read-only receipt (not even an UPDATE that keeps the same values).
    raw.exec("CREATE TRIGGER reject_rewrite BEFORE UPDATE ON node_executions BEGIN SELECT RAISE(ABORT, 'rewrite'); END");
    expect(await repo.blockResultSave(request)).toBe('already_applied');
    expect(await repo.blockResultSave({ ...request, dispatchToken: otherToken })).toBe('conflict');
    expect(nodes()).toEqual(after);
  },
);

it.each(['cancelled', 'canceled', 'failed', 'succeeded', 'completed', 'queued'])(
  'does not block a node whose parent is %s', async status => {
    raw.prepare('UPDATE flow_runs SET status = ?').run(status);
    const before = nodes();
    expect(await repo.blockResultSave(input)).toBe('conflict');
    expect(nodes()).toEqual(before);
  },
);

it.each([
  "UPDATE flow_runs SET retry_epoch = 1",
  "UPDATE flow_runs SET completed_at = 0",
  "UPDATE node_executions SET status = 'succeeded'",
  "UPDATE node_executions SET status = 'waiting'",
  "UPDATE node_executions SET status = 'blocked'",
  "UPDATE node_executions SET completed_at = 2",
  "UPDATE node_executions SET workflow_id = 'other-workflow'",
])('fails closed after %s', async sql => {
  raw.exec(sql);
  const before = nodes();
  expect(await repo.blockResultSave(input)).toBe('conflict');
  expect(nodes()).toEqual(before);
});

it.each([null, '{broken', 'null', '[]', '{}', JSON.stringify({ resultSaveDispatchToken: token.toUpperCase() })])(
  'requires an exact token in a parsed JSON object: %s', async value => {
    raw.prepare('UPDATE node_executions SET system_context_json = ?').run(value);
    const before = nodes();
    expect(await repo.blockResultSave(input)).toBe('conflict');
    expect(nodes()).toEqual(before);
  },
);

it('never uses another flow, sibling, case alias, older attempt, or older row for a reused attempt', async () => {
  const otherContext = JSON.stringify({ resultSaveDispatchToken: otherToken });
  insertNode('sibling', input.attempt, otherContext);
  insertNode(input.nodeId, input.attempt + 1, otherContext);
  const before = nodes();
  for (const opts of [{ flowId: 'FLOW-1' }, { nodeId: 'NODE-1' }, { attempt: 999 }]) {
    expect(await repo.blockResultSave({ ...input, ...opts })).toBe('not_found');
  }
  for (const opts of [{ nodeId: 'sibling' }, { attempt: input.attempt + 1 }, {}]) {
    expect(await repo.blockResultSave({ ...input, ...opts })).toBe('conflict');
  }
  expect(nodes()).toEqual(before);
  raw.prepare('DELETE FROM node_executions WHERE attempt > ?').run(input.attempt);
  insertNode(input.nodeId, input.attempt);
  const reused = nodes();
  expect(await repo.blockResultSave(input)).toBe('conflict');
  expect(nodes()).toEqual(reused);
});

it('never writes a parent managed by audited retry', async () => {
  raw.exec("INSERT INTO flow_retry_requests VALUES ('flow-1', 'v2_managed')");
  const before = nodes();
  expect(await repo.blockResultSave(input)).toBe('conflict');
  expect(nodes()).toEqual(before);
});

it.each([
  "UPDATE flow_runs SET status = 'cancelled', completed_at = 9",
  'UPDATE flow_runs SET retry_epoch = 1',
  "UPDATE node_executions SET status = 'succeeded', completed_at = 9, version = version + 1",
])('waits for an in-flight SQLite writer (%s) before deciding', async sql => {
  const started = gate();
  const release = gate();
  const first = db.transaction(async tx => {
    started.open();
    await release.promise;
    await tx.exec(sql, []);
  });
  await started.promise;
  const attempted = repo.blockResultSave(input);
  release.open();
  await first;
  expect(await attempted).toBe('conflict');
  expect(nodes()[0].error_text).toBe('prior note');
});

it('serializes duplicate concurrent blocks to one version increment', async () => {
  expect(await Promise.all([repo.blockResultSave(input), repo.blockResultSave(input)]))
    .toEqual(['applied', 'already_applied']);
  expect(nodes()[0].version).toBe(6);
});


it('accepts a reused row only with the new token and preserves its no-completion sentinel', async () => {
  raw.exec('UPDATE flow_runs SET retry_epoch = 1');
  const request = { ...input, retryEpoch: 1, dispatchToken: otherToken };
  expect(await repo.blockResultSave(request)).toBe('conflict');
  raw.prepare('UPDATE node_executions SET system_context_json = ?, completed_at = 0, version = 6')
    .run(JSON.stringify({ resultSaveDispatchToken: otherToken, resultSaveRetryEpoch: 1 }));
  expect(await repo.blockResultSave({ ...input, dispatchToken: otherToken })).toBe('conflict');
  expect(await repo.blockResultSave(request)).toBe('applied');
  expect(await repo.blockResultSave(request)).toBe('already_applied');
  expect(nodes()[0]).toMatchObject({ completed_at: 0, version: 7 });
});

it('reports unsupported for a known pre-fence schema and propagates other failures', async () => {
  raw.exec('ALTER TABLE node_executions DROP COLUMN version');
  const before = nodes();
  expect(await repo.blockResultSave(input)).toBe('unsupported');
  expect(nodes()).toEqual(before);
  raw.exec('DROP TABLE node_executions');
  await expect(repo.blockResultSave(input)).rejects.toThrow('no such table: node_executions');
});


it('keeps a higher attempt current even if a lower attempt was inserted later', async () => {
  insertNode(input.nodeId, input.attempt - 1);
  expect(await repo.blockResultSave({ ...input, attempt: input.attempt - 1 })).toBe('conflict');
  expect(await repo.blockResultSave(input)).toBe('applied');
  expect(nodes()[1]).toMatchObject({ status: 'running', version: 5 });
});


it.each([undefined, null, -1, 0, 1.5, '2', 3])('cannot rebase a token to epoch 2 with exact row marker %j', async marker => {
  raw.exec('UPDATE flow_runs SET retry_epoch = 2');
  raw.prepare('UPDATE node_executions SET system_context_json = ?')
    .run(JSON.stringify({ resultSaveDispatchToken: token, resultSaveRetryEpoch: marker }));
  const before = nodes();
  expect(await repo.blockResultSave({ ...input, retryEpoch: 2 })).toBe('conflict');
  expect(nodes()).toEqual(before);
});

it('ignores higher historical attempts after an epoch reset and preserves the exact dispatch context', async () => {
  raw.exec('UPDATE flow_runs SET retry_epoch = 2');
  const resetContext = JSON.stringify({ ...JSON.parse(context), resultSaveRetryEpoch: 2 });
  raw.prepare('UPDATE node_executions SET system_context_json = ?').run(resetContext);
  insertNode(input.nodeId, input.attempt + 1, JSON.stringify({ resultSaveRetryEpoch: 0 }), 'failed');
  insertNode(input.nodeId, input.attempt + 2, JSON.stringify({ resultSaveRetryEpoch: 1 }), 'failed');
  const before = nodes();
  const request = { ...input, retryEpoch: 2 };
  expect(await repo.blockResultSave(request)).toBe('applied');
  expect(await repo.blockResultSave(request)).toBe('already_applied');
  expect(nodes()).toEqual([{ ...before[0], status: 'blocked', error_text: RESULT_SAVE_BLOCK_REASON,
    version: 6, gmt_modified: expect.any(Number) }, ...before.slice(1)]);
});

it.each([
  '{}', '{broken', 'null', '{"resultSaveRetryEpoch":null}', '{"resultSaveRetryEpoch":-1}',
  '{"resultSaveRetryEpoch":1.5}', '{"resultSaveRetryEpoch":"1"}',
  '{"resultSaveRetryEpoch":2}', '{"resultSaveRetryEpoch":3}',
])('rejects a higher attempt without proof of an older epoch: %s', async higherContext => {
  raw.exec('UPDATE flow_runs SET retry_epoch = 2');
  raw.prepare('UPDATE node_executions SET system_context_json = ?')
    .run(JSON.stringify({ resultSaveDispatchToken: token, resultSaveRetryEpoch: 2 }));
  insertNode(input.nodeId, input.attempt + 1, JSON.stringify({ resultSaveRetryEpoch: 1 }));
  insertNode(input.nodeId, input.attempt + 2, higherContext);
  const before = nodes();
  expect(await repo.blockResultSave({ ...input, retryEpoch: 2 })).toBe('conflict');
  expect(nodes()).toEqual(before);
});


it('keeps the result-save block when a legacy completion arrives by ID or attempt', async () => {
  raw.exec('ALTER TABLE node_executions ADD COLUMN embedded_session_key TEXT; ALTER TABLE node_executions ADD COLUMN resolved_prompt TEXT;');
  expect(await repo.blockResultSave(input)).toBe('applied');
  const projected = nodes();
  const completion = { status: 'failed', completedAt: 3 };
  expect(await repo.updateCompletion(Number(projected[0].id), completion)).toBe(false);
  expect(await repo.updateCompletionByFlowNode(input.flowId, input.nodeId, input.attempt, completion)).toBe(false);
  expect(nodes()).toEqual(projected);
});
