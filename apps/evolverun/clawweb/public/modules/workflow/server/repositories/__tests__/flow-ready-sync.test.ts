// @vitest-environment node
import Database from 'better-sqlite3';
import { afterEach, expect, it, vi } from 'vitest';
import { runMigrations, SqliteDatabase } from '@avernet/clawweb-shared/server/db';
import type { FanoutChildStart } from '../fanout-state-repository.js';
import { FlowRunRepository } from '../flow-run-repository.js';
import { NodeExecutionRepository } from '../node-execution-repository.js';
import { childInput, group } from './fanout-state-fixture.js';
import { parentRelationFixture } from '../../routes/internal/__tests__/parent-relation-fixture.js';

const run = { flowId: 'flow', workflowId: 'wf', status: 'running', startedAt: 1, originBotId: 'bot:owner' };
const cleanup = { flowControl: false, metrics: false, alerts: false };
const closes: Array<() => Promise<void>> = [];
afterEach(async () => {
  vi.restoreAllMocks();
  for (const close of closes.splice(0)) await close();
});

// Decisions can predate registration or survive deletion. Only repository writes maintain the index.
function seedCard(raw: Database.Database, flowId: string) {
  raw.prepare(`INSERT INTO approval_cards (flow_id, node_id, workflow_id, approver_ids, status, created_at, resolved_at)
    VALUES (?, 'approval', 'wf', '1', 'approved', 1, 12)`).run(flowId);
}

async function fixture(flowId = run.flowId) {
  const probes: string[] = [];
  const raw = new Database(':memory:', { verbose(sql) {
    if (typeof sql === 'string' && /\bFROM approval_cards\b/i.test(sql)) probes.push(sql);
  } });
  const db = new SqliteDatabase(raw);
  closes.push(() => db.close());
  await runMigrations(db, 'sqlite');
  seedCard(raw, flowId);
  const repo = new FlowRunRepository(db);
  const ready = () => raw.prepare('SELECT card_id, origin_bot_id, resolved_at FROM approval_ready_index ORDER BY card_id').all();
  const parent = () => raw.prepare('SELECT * FROM flow_runs WHERE flow_id = ?').get(flowId);
  return { raw, db, repo, ready, parent, probes };
}

// Keep the real SQLite transaction, queries and all writes except the failing statement.
function rejectWrites(db: SqliteDatabase, statement: RegExp) {
  const error = new Error('write unavailable');
  const transaction = db.transaction.bind(db);
  const spy = vi.spyOn(db, 'transaction').mockImplementation(work => transaction(tx => {
    const exec = tx.exec.bind(tx);
    tx.exec = async (sql, params) => {
      if (statement.test(sql)) throw error;
      return exec(sql, params);
    };
    return work(tx);
  }));
  return { error, restore: () => spy.mockRestore() };
}

it('projects only outstanding decisions on registration, owner transfer, deletion and re-registration', async () => {
  const { raw, repo, ready } = await fixture();
  raw.exec(`INSERT INTO approval_cards (flow_id,node_id,workflow_id,approver_ids,status,created_at,resolved_at,processed_at) VALUES
    ('flow','b','wf','1','rejected',1,13,NULL), ('flow','c','wf','1','approved',1,14,15), ('flow','d','wf','1','pending',1,NULL,NULL)`);
  const expected = (origin_bot_id: string | null) => [
    { card_id: 1, origin_bot_id, resolved_at: 12 }, { card_id: 2, origin_bot_id, resolved_at: 13 },
  ];
  expect(await repo.insert(run)).toBe(true);
  expect(ready()).toEqual(expected(run.originBotId));
  expect(await repo.updateSessionInfo('flow', { originBotId: 'other' }, run)).toBe(true);
  expect(ready()).toEqual(expected('other'));
  expect(await repo.updateSessionInfo('flow', { originBotId: null })).toBe(true);
  expect(ready()).toEqual(expected(null));
  expect(await repo.deleteByFlowId('flow')).toBe(true);
  expect(ready()).toEqual([]);
  expect(await repo.insert(run)).toBe(true);
  expect(ready()).toEqual(expected(run.originBotId));
  expect(await repo.deleteWithRelatedData('flow', cleanup)).toMatchObject({ status: 'deleted' });
  expect(ready()).toEqual([]);
});

it('removes on settlement and timeout, restores on either retry path, and removes on abort', async () => {
  const { repo, ready, probes } = await fixture();
  await repo.insert(run);
  const completion = { status: 'failed', completedAt: 20 };
  expect(await repo.updateCompletionOutcome('flow', completion)).toBe('updated');
  expect(ready()).toEqual([]);
  probes.length = 0;
  expect(await repo.updateCompletionOutcome('flow', completion)).toBe('duplicate');
  expect(await repo.updateSessionInfo('flow', { originBotId: 'other' })).toBe(true);
  expect(probes).toEqual([]);
  expect(await repo.resumeForRetry('flow', 1)).toBe('resumed');
  const expected = [{ card_id: 1, origin_bot_id: 'other', resolved_at: 12 }];
  expect(ready()).toEqual(expected);
  expect(await repo.markFailedIfRunning('flow', { reason: 'timeout', completedAt: 21, retryEpoch: 1 })).toBe(true);
  expect(ready()).toEqual([]);
  expect(await repo.resumeForRetry('flow', 2, '{"retryEpoch":2}')).toBe('resumed');
  expect(ready()).toEqual(expected);
  expect(await repo.abort('flow', 'stop', 2)).toBe(true);
  expect(ready()).toEqual([]);
});

it('restores delivery when retry clears a completion timestamp even with a nonterminal status', async () => {
  const { raw, repo, ready } = await fixture();
  raw.exec(`INSERT INTO flow_runs (flow_id, workflow_id, status, started_at, completed_at)
    VALUES ('flow', 'wf', 'waiting', 1, 0)`);
  expect(await repo.resumeForRetry('flow', 1)).toBe('resumed');
  expect(ready()).toEqual([{ card_id: 1, origin_bot_id: null, resolved_at: 12 }]);
});

it.each(['canceled', 'cancelled'])('only probes for a successful eligibility change, including status-only %s', async status => {
  const { repo, db, ready, probes } = await fixture();
  await repo.insert(run);
  expect(probes.length).toBeGreaterThan(0);
  probes.length = 0;
  expect(await repo.updateSessionInfo('flow', { originBotId: 'other' }, { ...run, originBotId: null })).toBe(false);
  expect(await repo.updateSessionInfo('flow', { originBotId: run.originBotId })).toBe(true);
  expect(await repo.updateSessionInfo('flow', { originSessionId: 'new' })).toBe(true);
  expect(await repo.updateNodeCount('flow', 5)).toBe(true);
  expect(await repo.updateCurrentPhase('flow', 'P2')).toBe(true);
  expect(await repo.updateStatus('flow', 'waiting')).toBe(true);
  expect(await repo.resumeForRetry('flow', 1)).toBe('resumed');
  expect(await repo.resumeForRetry('flow', 1)).toBe('resumed');
  expect(await repo.resumeForRetry('flow', 2, '{"retryEpoch":2}')).toBe('resumed');
  await db.transaction(async tx => {
    const exec = vi.spyOn(tx, 'exec').mockResolvedValueOnce({ affectedRows: 0 });
    expect(await new FlowRunRepository(tx).updateStatus('flow', status, 2)).toBe(false);
    expect(exec).toHaveBeenCalledOnce();
  });
  expect(probes).toEqual([]);
  expect(ready()).toHaveLength(1);
  expect(await repo.updateStatus('flow', status, 2)).toBe(true);
  expect(ready()).toEqual([]);
});

it('preserves legacy boolean write failures unrelated to the ready index', async () => {
  const { db, repo, ready } = await fixture();
  expect(await repo.insert(run)).toBe(true);
  expect(await repo.insert(run)).toBe(false);
  const { error } = rejectWrites(db, /^(UPDATE|DELETE FROM) flow_runs/);
  expect(await repo.updateSessionInfo('flow', { originBotId: 'other' })).toBe(false);
  await expect(repo.updateSessionInfo('flow', { originBotId: 'other' }, run)).rejects.toBe(error);
  expect(await repo.deleteByFlowId('flow')).toBe(false);
  expect(ready()).toEqual([{ card_id: 1, origin_bot_id: run.originBotId, resolved_at: 12 }]);
});

it('rejects a failed index insert out of an enclosing registration transaction and rolls back retry admission', async () => {
  const { raw, repo, db, parent, ready } = await fixture();
  const { error } = rejectWrites(db, /^INSERT INTO approval_ready_index/);
  await expect(db.transaction(async tx => {
    await tx.exec("INSERT INTO flow_events (event_id, flow_id, workflow_id, event_type, time) VALUES ('e','flow','wf','start',1)");
    await new FlowRunRepository(tx).insert(run);
  })).rejects.toBe(error);
  expect(parent()).toBeUndefined();
  expect(raw.prepare('SELECT * FROM flow_events').all()).toEqual([]);
  expect(await repo.insert({ ...run, status: ' Failed ' })).toBe(true);
  const before = parent();
  await expect(repo.resumeForRetry('flow', 1)).rejects.toBe(error);
  await expect(repo.resumeForRetry('flow', 1, '{"retryEpoch":1}')).rejects.toBe(error);
  expect(parent()).toEqual(before);
  expect(ready()).toEqual([]);
});

it('rolls back ownership, settlement and both delete paths including related rows on index failure', async () => {
  const { db, raw, repo, parent, ready } = await fixture();
  await repo.insert(run);
  raw.exec("INSERT INTO flow_events (event_id, flow_id, workflow_id, event_type, time) VALUES ('e','flow','wf','start',1)");
  const { error } = rejectWrites(db, /^(UPDATE|DELETE FROM) approval_ready_index/);
  const before = parent();
  await expect(repo.updateSessionInfo('flow', { originBotId: 'other', originSessionId: 'new' })).rejects.toBe(error);
  await expect(repo.updateCompletion('flow', { status: 'succeeded', completedAt: 2 })).rejects.toBe(error);
  await expect(repo.deleteByFlowId('flow')).rejects.toBe(error);
  await expect(repo.deleteWithRelatedData('flow', cleanup)).rejects.toBe(error);
  expect(parent()).toEqual(before);
  expect(raw.prepare('SELECT event_id FROM flow_events').all()).toEqual([{ event_id: 'e' }]);
  expect(ready()).toEqual([{ card_id: 1, origin_bot_id: run.originBotId, resolved_at: 12 }]);
});

it('rolls back node and parent failure together if the approval cannot be removed', async () => {
  const { db, raw, repo, parent, ready } = await fixture();
  await repo.insert(run);
  const nodes = new NodeExecutionRepository(db);
  const target = { flowId: 'flow', nodeId: 'node', attempt: 1, retryEpoch: 0, dispatchToken: 'e8370104-8583-456b-b2bd-b3b4fa206382' };
  expect(await nodes.registerResultSaveDispatch({ ...target, workflowId: 'wf', executorType: 'agent' })).toBe('applied');
  const { error, restore } = rejectWrites(db, /^DELETE FROM approval_ready_index/);
  await expect(nodes.failResultSave(target)).rejects.toBe(error);
  expect(parent()).toMatchObject({ status: 'running', completed_at: null });
  expect(raw.prepare('SELECT status FROM node_executions').get()).toEqual({ status: 'running' });
  expect(ready()).toHaveLength(1);
  restore();
  expect(await nodes.failResultSave(target)).toBe('applied');
  expect(ready()).toEqual([]);
});

it('indexes managed child creation and terminal checkpoints, not rejoin or running checkpoints', async () => {
  const child = 'child-fanout';
  const { raw, repo, ready, probes } = await fixture(child);
  raw.exec("INSERT INTO workflow_specs (workflow_id, spec_json, version) VALUES ('child-wf', '{}', 1)");
  await repo.insert({ ...run, flowId: 'parent', workflowId: 'parent-wf' });
  const fanout = repo.fanoutState;
  await fanout.saveGroup('parent', 'fanout', { group: group(), expectedRevision: null });
  const start = () => fanout.startOrGetChild('parent', child, childInput() as FanoutChildStart);
  const started = await start();
  expect(ready()).toHaveLength(1);
  probes.length = 0;
  expect((await start()).created).toBe(false);
  const waiting = await fanout.checkpointChild('parent', child, { expectedRevision: 1, stateJson: started.run.stateJson, status: 'waiting' });
  expect(probes).toEqual([]);
  await fanout.checkpointChild('parent', child, { expectedRevision: 2, stateJson: waiting.stateJson, status: 'timed_out' });
  expect(ready()).toEqual([]);
});

it('keeps native child registration and its ready row atomic with the parent link', async () => {
  const f = await parentRelationFixture(true);
  closes.push(f.close);
  seedCard(f.raw, f.body.flow_id);
  const { restore } = rejectWrites(f.db, /^INSERT INTO flow_run_links/);
  expect((await f.post()).status).toBe(503);
  expect(f.child()).toBeUndefined();
  expect(await f.db.query('SELECT * FROM approval_ready_index')).toEqual([]);
  restore();
  expect((await f.post()).status).toBe(201);
  expect(await f.db.query('SELECT origin_bot_id FROM approval_ready_index')).toEqual([{ origin_bot_id: f.body.origin_bot_id }]);
});
