import { randomUUID } from 'node:crypto';
import Database from 'better-sqlite3';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import { LegacyNodeWriteConflict, NodeExecutionRepository } from '../node-execution-repository.js';
import { RESULT_SAVE_BLOCK_REASON } from '../node-result-save-block.js';

const [token, otherToken] = [randomUUID(), randomUUID()];
const input = { flowId: 'flow', nodeId: 'node', attempt: 1, retryEpoch: 0, dispatchToken: token, workflowId: 'wf', executorType: 'embedded-agent' };
const context = (epoch: number, dispatch = token) => JSON.stringify({ resultSaveRetryEpoch: epoch, resultSaveDispatchToken: dispatch });
let raw: Database.Database;
let db: SqliteDatabase;
let repo: NodeExecutionRepository;
const rows = () => raw.prepare('SELECT * FROM node_executions ORDER BY id').all() as Record<string, unknown>[];
const legacyStart = { ...input, status: 'running', startedAt: 1 };
const terminal = { status: 'succeeded', completedAt: 5, outputJson: '{"result":true}' };

beforeEach(() => {
  raw = new Database(':memory:'); db = new SqliteDatabase(raw); repo = new NodeExecutionRepository(db);
  raw.exec(`CREATE TABLE flow_runs (flow_id TEXT COLLATE NOCASE PRIMARY KEY, workflow_id TEXT, status TEXT, retry_epoch INTEGER, completed_at INTEGER);
    CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT);
    CREATE TABLE node_executions (id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE, node_id TEXT COLLATE NOCASE,
      workflow_id TEXT, attempt INTEGER, status TEXT, version INTEGER, completed_at INTEGER, error_text TEXT, system_context_json TEXT,
      input_json TEXT, output_json TEXT, token_usage_json TEXT, duration_ms INTEGER, executor_type TEXT, node_title TEXT,
      progress_message TEXT, session_key TEXT, session_id TEXT, embedded_session_key TEXT, resolved_prompt TEXT, started_at INTEGER,
      gmt_create INTEGER, gmt_modified INTEGER);
    INSERT INTO flow_runs VALUES ('flow', 'wf', 'running', 0, NULL);`);
});
afterEach(async () => { await db.close(); });

it('persists the running projection with start metadata and injected ownership, once only', async () => {
  const request = { ...input, nodeTitle: 'Render', progressMessage: 'Preparing', inputJson: '{"a":1}', sessionKey: 'sk', sessionId: 'si',
    embeddedSessionKey: 'k'.repeat(513), systemContext: { resultSaveRetryEpoch: 9, resultSaveDispatchToken: otherToken, trace: { ok: true } },
    resolvedPrompt: 'Run the flow' };
  expect(await repo.registerResultSaveDispatch(request)).toBe('applied');
  const prepared = rows();
  expect(prepared).toMatchObject([{ flow_id: 'flow', workflow_id: 'wf', node_id: 'node', attempt: 1, status: 'running', version: 1,
    executor_type: 'embedded-agent', node_title: 'Render', progress_message: 'Preparing', input_json: '{"a":1}', session_key: 'sk',
    session_id: 'si', embedded_session_key: 'k'.repeat(512), resolved_prompt: 'Run the flow', started_at: expect.any(Number), completed_at: null }]);
  expect(JSON.parse(String(prepared[0].system_context_json))).toEqual({ resultSaveRetryEpoch: 0, resultSaveDispatchToken: token, trace: { ok: true }, resultSaveDispatchPrepared: true });
  raw.exec("CREATE TRIGGER reject_rewrite BEFORE UPDATE ON node_executions BEGIN SELECT RAISE(ABORT, 'rewrite'); END");
  expect(await repo.registerResultSaveDispatch({ ...request, nodeTitle: 'Do not overwrite' })).toBe('already_applied');
  expect(await repo.registerResultSaveDispatch({ ...input, dispatchToken: otherToken })).toBe('conflict');
  expect(await repo.registerResultSaveDispatch({ ...input, executorType: 'other' })).toBe('conflict');
  expect(rows()).toEqual(prepared);
});

it('serializes concurrent registration and can immediately block the prepared projection', async () => {
  expect(await Promise.all([repo.registerResultSaveDispatch(input), repo.registerResultSaveDispatch(input),
    repo.registerResultSaveDispatch({ ...input, dispatchToken: otherToken })])).toEqual(['applied', 'already_applied', 'conflict']);
  expect(await repo.blockResultSave(input)).toBe('applied');
  expect(await repo.registerResultSaveDispatch(input)).toBe('conflict');
  expect(rows()).toMatchObject([{ status: 'blocked', error_text: RESULT_SAVE_BLOCK_REASON, version: 2, completed_at: null }]);
});

it('does not write for a missing, wrong-workflow or wrong-epoch parent', async () => {
  expect(await repo.registerResultSaveDispatch({ ...input, flowId: 'FLOW' })).toBe('not_found');
  expect(await repo.registerResultSaveDispatch({ ...input, workflowId: 'WF' })).toBe('conflict');
  expect(await repo.registerResultSaveDispatch({ ...input, retryEpoch: 1 })).toBe('conflict');
  expect(rows()).toEqual([]);
});

it.each([
  "UPDATE flow_runs SET status = 'cancelled'", "UPDATE flow_runs SET status = 'succeeded'", "UPDATE flow_runs SET completed_at = 0",
  'UPDATE flow_runs SET retry_epoch = 2', "INSERT INTO flow_retry_requests VALUES ('flow', 'v2_managed')",
])('rechecks serialized parent mutations before inserting: %s', async sql => {
  const earlier = db.transaction(async tx => { await tx.exec(sql); });
  const start = repo.registerResultSaveDispatch(input);
  await earlier;
  expect(await start).toBe('conflict');
  expect(rows()).toEqual([]);
});

it.each([null, '{}', '{malformed', '{"resultSaveRetryEpoch":"0"}', `{"resultSaveDispatchToken":"${token}"}`])(
  'does not adopt an existing unproven row at baseline: %s', async systemContextJson => {
    await repo.insert({ ...legacyStart, systemContextJson });
    const before = rows();
    expect(await repo.registerResultSaveDispatch(input)).toBe('conflict');
    expect(rows()).toEqual(before);
  },
);

it('refuses same-epoch terminal, completed-running and ambiguous duplicate rows', async () => {
  await repo.registerResultSaveDispatch(input);
  raw.exec("UPDATE node_executions SET status = 'succeeded', completed_at = 1");
  expect(await repo.registerResultSaveDispatch(input)).toBe('conflict');
  raw.exec("UPDATE node_executions SET status = 'running'");
  expect(await repo.registerResultSaveDispatch(input)).toBe('conflict');
  raw.exec("UPDATE node_executions SET completed_at = NULL; INSERT INTO node_executions (flow_id, node_id, attempt) VALUES ('flow','node',1)");
  expect(await repo.registerResultSaveDispatch(input)).toBe('conflict');
});

it('reuses a marked older tuple with fresh metadata, preserving higher historical attempts', async () => {
  await repo.registerResultSaveDispatch({ ...input, nodeTitle: 'old' });
  await repo.registerResultSaveDispatch({ ...input, attempt: 2 });
  raw.exec(`UPDATE flow_runs SET retry_epoch = 1; UPDATE node_executions SET status = 'failed', completed_at = 3,
    output_json = '{}', token_usage_json = '{}', error_text = 'old error', duration_ms = 1;`);
  const [old, higher] = rows();
  expect(await repo.registerResultSaveDispatch({ ...input, retryEpoch: 1 })).toBe('conflict'); // no token rebasing
  const next = { ...input, retryEpoch: 1, dispatchToken: otherToken, nodeTitle: 'new' };
  expect(await repo.registerResultSaveDispatch(next)).toBe('applied');
  expect(rows()[0]).toMatchObject({ id: old.id, status: 'running', version: 2, node_title: 'new', completed_at: null,
    output_json: null, token_usage_json: null, duration_ms: null, error_text: null });
  expect(rows()[1]).toEqual(higher);
  expect(await repo.blockResultSave(next)).toBe('applied');
});

it.each([undefined, null, -1, 0.5, '0', 1, 2])('does not ignore a higher attempt with epoch %j', async epoch => {
  raw.exec('UPDATE flow_runs SET retry_epoch = 1');
  await repo.insert({ ...legacyStart, attempt: 3, status: 'failed', systemContextJson: JSON.stringify({ resultSaveRetryEpoch: epoch }) });
  expect(await repo.registerResultSaveDispatch({ ...input, retryEpoch: 1 })).toBe('conflict');
  expect(rows()).toHaveLength(1);
});

it.each(['tuple', 'id'])('fences stale starts, completions and fallback inserts; accepts matching terminal by %s', async mode => {
  await repo.registerResultSaveDispatch(input);
  const [prepared] = rows();
  const id = Number(prepared.id);
  const complete = (value: Parameters<NodeExecutionRepository['updateCompletion']>[1]) => mode === 'tuple'
    ? repo.updateCompletionByFlowNode(input.flowId, input.nodeId, input.attempt, value) : repo.updateCompletion(id, value);
  expect(await repo.insert({ ...legacyStart, systemContextJson: context(0), nodeTitle: 'must not overwrite' })).toBe(id);
  for (const systemContextJson of [undefined, context(1), context(0, otherToken), JSON.stringify({ resultSaveDispatchToken: token })]) {
    expect(await complete({ ...terminal, systemContextJson })).toBe(false);
  }
  expect(await complete({ ...terminal, expectedVersion: 99, systemContextJson: context(0) })).toBe(false);
  expect(await complete({ status: 'running', completedAt: 0, systemContextJson: context(0) })).toBe(false);
  await expect(repo.insert({ ...legacyStart, ...terminal, systemContextJson: context(0) })).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
  await expect(repo.insert({ ...legacyStart, nodeId: 'NODE' })).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
  expect(rows()).toEqual([prepared]);
  raw.exec('UPDATE flow_runs SET retry_epoch = 1');
  expect(await complete({ ...terminal, systemContextJson: context(0) })).toBe(false);
  raw.exec('UPDATE flow_runs SET retry_epoch = 0');
  const terminalContext = JSON.stringify({ ...JSON.parse(context(0)), terminalEvidence: true });
  expect(await complete({ ...terminal, systemContextJson: terminalContext })).toBe(true);
  expect(rows()[0]).toMatchObject({ status: 'succeeded', version: 2 });
  expect(JSON.parse(String(rows()[0].system_context_json))).toEqual({ ...JSON.parse(terminalContext), resultSaveDispatchPrepared: true });
  expect(await repo.blockResultSave(input)).toBe('conflict');
});

it('keeps protected blocks immutable through completion and fallback; leaves unrelated legacy writes alone', async () => {
  await repo.registerResultSaveDispatch(input);
  expect(await repo.blockResultSave(input)).toBe('applied');
  const [blocked] = rows();
  expect(await repo.updateCompletion(Number(blocked.id), { ...terminal, systemContextJson: context(0) })).toBe(false);
  expect(await repo.updateCompletionByFlowNode(input.flowId, input.nodeId, input.attempt, terminal)).toBe(false);
  await expect(repo.insert({ ...legacyStart, ...terminal })).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
  const id = await repo.insert({ ...legacyStart, nodeId: 'sibling' });
  expect(id).toBeGreaterThan(0);
  expect(await repo.updateCompletionByFlowNode(input.flowId, 'sibling', 1, terminal)).toBe(true);
  expect(await repo.updateCompletion(id, { ...terminal, status: 'failed' })).toBe(true);
  expect(rows()[0]).toEqual(blocked);
});

it('still permits an ordinary by-ID completion on a pre-version legacy schema', async () => {
  const id = await repo.insert(legacyStart);
  raw.exec('ALTER TABLE node_executions DROP COLUMN version');
  expect(await repo.updateCompletion(id, terminal)).toBe(true);
  expect(rows()).toMatchObject([{ id, status: 'succeeded' }]);
  expect(await repo.registerResultSaveDispatch(input)).toBe('unsupported');
});

it.each(['tuple','id'])('allows delayed tokenless legacy completion without erasing dispatch proof by %s', async mode => {
  const id = await repo.insert({ ...legacyStart, systemContextJson: context(0) });
  const complete = (systemContextJson?: string) => mode === 'tuple' ? repo.updateCompletionByFlowNode('flow','node',1,{ ...terminal, systemContextJson })
    : repo.updateCompletion(id,{ ...terminal, systemContextJson });
  expect(await complete(context(0, otherToken))).toBe(false);
  await expect(repo.insert({ ...legacyStart, ...terminal, systemContextJson: context(0, otherToken) })).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
  expect(await complete(context(1))).toBe(false);
  raw.exec('UPDATE flow_runs SET retry_epoch=1');
  expect(await complete()).toBe(false);
  raw.exec('UPDATE flow_runs SET retry_epoch=0');
  expect(await complete(JSON.stringify({ callback: true }))).toBe(true);
  expect(JSON.parse(String(rows()[0].system_context_json))).toEqual({ ...JSON.parse(context(0)), callback: true });
  expect(await repo.blockResultSave(input)).toBe('conflict');
});

it('promotes the exact same-token legacy start before acknowledging dedicated preparation', async () => {
  await repo.insert({ ...legacyStart, systemContextJson: context(0) });
  expect(await repo.registerResultSaveDispatch(input)).toBe('applied');
  expect(await repo.registerResultSaveDispatch(input)).toBe('already_applied');
  expect(await repo.updateCompletionByFlowNode('flow','node',1,terminal)).toBe(false);
  expect(await repo.updateCompletionByFlowNode('flow','node',1,{ ...terminal, systemContextJson: context(0) })).toBe(true);
  expect(JSON.parse(String(rows()[0].system_context_json))).toMatchObject({ resultSaveDispatchPrepared: true });
});

function setFencedEpoch(epoch: number) {
  raw.exec(`CREATE TABLE flow_events (flow_id TEXT, workflow_id TEXT, node_id TEXT, event_type TEXT, event_id TEXT, data_json TEXT);`);
  const priorNodeExecutionId = String(raw.prepare('SELECT MAX(id) FROM node_executions').pluck().get());
  raw.prepare('INSERT INTO flow_events VALUES (?, ?, ?, ?, ?, ?)').run(input.flowId, input.workflowId, input.nodeId,
    'node_recovery_retry_admitted', `cortex-retry-admitted:${epoch}:request`, JSON.stringify({ retryEpoch: epoch, requestId: 'request', priorNodeExecutionId }));
  raw.prepare('UPDATE flow_runs SET retry_epoch = ?').run(epoch);
}

it.each([null, '{malformed', '{}', '{"resultSaveRetryEpoch":0}',
  JSON.stringify({ resultSaveRetryEpoch: 0, resultSaveDispatchToken: 12 }), context(2)])(
  'does not append, reset or permit tracker fallback for unproven history: %s', async persisted => {
    expect(await repo.registerResultSaveDispatch(input)).toBe('applied');
    raw.prepare("UPDATE node_executions SET system_context_json = ?, status = 'failed', completed_at = 3").run(persisted);
    setFencedEpoch(1);
    const before = rows();
    const next = { ...input, retryEpoch: 1, dispatchToken: otherToken };
    expect(await repo.registerResultSaveDispatch(next)).toBe('conflict');
    expect(await repo.registerRecoveryResultSaveDispatch(next)).toBe('conflict');
    await expect(repo.insert({ ...legacyStart, ...terminal, attempt: 2 })).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
    expect(rows()).toEqual(before);
  },
);

it.each([context(0, otherToken), context(1), context(1, otherToken), '{malformed'])(
  'refuses all protected writers when another same-tuple row makes generation ownership ambiguous: %s', async ambiguous => {
    expect(await repo.registerResultSaveDispatch(input)).toBe('applied');
    setFencedEpoch(1);
    const next = { ...input, retryEpoch: 1, dispatchToken: otherToken };
    expect(await repo.registerRecoveryResultSaveDispatch(next)).toBe('applied');
    raw.prepare(`INSERT INTO node_executions (flow_id, workflow_id, node_id, attempt, status, version, system_context_json)
      VALUES (?, ?, ?, ?, 'running', 1, ?)`).run(input.flowId, input.workflowId, input.nodeId, input.attempt, ambiguous);
    const before = rows();
    const current = { systemContextJson: context(1, otherToken) };
    expect(await repo.registerResultSaveDispatch(next)).toBe('conflict');
    expect(await repo.registerRecoveryResultSaveDispatch(next)).toBe('conflict');
    expect(await repo.blockResultSave(next)).toBe('conflict');
    await expect(repo.insert({ ...legacyStart, ...current })).rejects.toBeInstanceOf(LegacyNodeWriteConflict);
    expect(await repo.updateCompletionByFlowNode(input.flowId, input.nodeId, input.attempt, { ...terminal, ...current })).toBe(false);
    expect(await repo.updateCompletion(Number(before[1].id), { ...terminal, ...current })).toBe(false);
    expect(rows()).toEqual(before);
  },
);


it('does not replace history even if the SQLite tuple constraint defaults to replacement', async () => {
  const ddl = raw.prepare("SELECT sql FROM sqlite_master WHERE name = 'node_executions'").pluck().get() as string;
  raw.exec('DROP TABLE node_executions');
  raw.exec(`${ddl.slice(0, -1)}, UNIQUE (flow_id, node_id, attempt) ON CONFLICT REPLACE)`);
  expect(await repo.registerResultSaveDispatch(input)).toBe('applied');
  const before = rows();
  setFencedEpoch(1);
  const next = { ...input, retryEpoch: 1, dispatchToken: otherToken };
  expect(await repo.registerResultSaveDispatch(next)).toBe('conflict');
  expect(await repo.registerRecoveryResultSaveDispatch(next)).toBe('unsupported');
  expect(rows()).toEqual(before);
});
