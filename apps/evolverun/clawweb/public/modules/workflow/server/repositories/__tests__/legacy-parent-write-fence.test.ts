// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { FlowRunRepository } from '../flow-run-repository.js';
import { NOW_SECONDS, timeoutFixture } from './timeout-write.fixture.js';

let f: ReturnType<typeof timeoutFixture>;
beforeEach(() => {
  f = timeoutFixture();
  f.raw.exec(`ALTER TABLE flow_runs ADD COLUMN workflow_id TEXT DEFAULT 'wf';
    ALTER TABLE flow_runs ADD COLUMN origin_session_key TEXT;
    ALTER TABLE flow_runs ADD COLUMN origin_session_id TEXT;
    ALTER TABLE flow_runs ADD COLUMN origin_bot_id TEXT;
    ALTER TABLE flow_runs ADD COLUMN node_count INTEGER;
    ALTER TABLE flow_runs ADD COLUMN params_json TEXT`);
});
afterEach(async () => { await f.close(); });

function createMailbox() {
  // Only the original mailbox columns are needed, before any audit migration.
  f.raw.exec('CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT)');
}

const completion = (retryEpoch?: number, status = 'succeeded') => ({ status, retryEpoch, completedAt: NOW_SECONDS });
const timeout = (retryEpoch?: number) => ({ reason: 'watchdog timeout', retryEpoch, completedAt: NOW_SECONDS });
const state = (epoch?: number) => JSON.stringify({ retryEpoch: epoch, currentPhase: 'P2' });

const writes: Array<{
  path: string;
  write: (runs: FlowRunRepository, epoch?: number) => Promise<boolean | string>;
  allowed: boolean | string;
  blocked: boolean | string;
}> = [
  { path: 'completion', write: (runs, epoch) => runs.updateCompletionOutcome('flow', completion(epoch)),
    allowed: 'updated', blocked: 'rejected' },
  { path: 'cancel via completion', write: (runs, epoch) => runs.updateCompletionOutcome('flow', completion(epoch, 'cancelled')),
    allowed: 'updated', blocked: 'rejected' },
  { path: 'status', write: (runs, epoch) => runs.updateStatus('flow', 'waiting', epoch), allowed: true, blocked: false },
  { path: 'cancel via status', write: (runs, epoch) => runs.updateStatus('flow', 'cancelled', epoch), allowed: true, blocked: false },
  { path: 'phase mirror', write: (runs, epoch) => runs.updateCurrentPhase('flow', 'P2', epoch), allowed: true, blocked: false },
  { path: 'state mirror', write: (runs, epoch) => runs.updateStateJson('flow', state(epoch), epoch), allowed: true, blocked: false },
  { path: 'fail-if-running', write: (runs, epoch) => runs.markFailedIfRunning('flow', timeout(epoch)), allowed: true, blocked: false },
  { path: 'abort', write: (runs, epoch) => runs.abort('flow', 'stop', epoch), allowed: true, blocked: false },
  { path: 'increment succeeded count', write: runs => runs.incrementNodeCount('flow', 'succeeded_count'), allowed: true, blocked: false },
  { path: 'increment failed count', write: runs => runs.incrementNodeCount('flow', 'failed_count'), allowed: true, blocked: false },
  { path: 'set node count', write: runs => runs.updateNodeCount('flow', 7), allowed: true, blocked: false },
  { path: 'scoped session update', write: runs => runs.updateSessionInfo('flow', { originSessionKey: 'session' },
    { workflowId: 'wf', originBotId: null }), allowed: true, blocked: false },
  { path: 'unscoped session update', write: runs => runs.updateSessionInfo('flow', { originSessionId: 'session' }), allowed: true, blocked: false },
  { path: 'delete', write: runs => runs.deleteByFlowId('flow'), allowed: true, blocked: false },
];

describe('audited retry-owned legacy parent writes', () => {
  it.each(writes)('rejects $path even at the matching current epoch', async ({ write, blocked }) => {
    f.seed({}, { epoch: 2 });
    createMailbox();
    f.raw.exec(`INSERT INTO flow_retry_requests VALUES ('flow', 'v2_managed');
      UPDATE flow_runs SET params_json = '{"_clawmind_state":"{}"}'`);
    const parentBefore = f.row();
    const mailboxBefore = f.raw.prepare('SELECT * FROM flow_retry_requests').all();

    expect(await write(f.repo, 2)).toBe(blocked);
    expect(f.row()).toEqual(parentBefore);
    expect(f.raw.prepare('SELECT * FROM flow_retry_requests').all()).toEqual(mailboxBefore);
  });

  it('blocks a same-value terminal acknowledgement and deletion before v2 admission advances the epoch', async () => {
    f.seed({}, { status: 'failed' });
    createMailbox();
    f.raw.exec(`INSERT INTO flow_retry_requests VALUES ('flow', 'v2_managed');
      UPDATE flow_runs SET current_phase = 'P1'`);
    const before = f.row();

    expect(await f.repo.updateCompletionOutcome('flow', completion(undefined, 'failed'))).toBe('rejected');
    expect(await f.repo.updateCurrentPhase('flow', 'P1')).toBe(false);
    expect(await f.repo.updateStateJson('flow', '{}')).toBe(false);
    expect(await f.repo.deleteByFlowId('flow')).toBe(false);
    expect(f.row()).toEqual(before);
  });

  it('rejects when an ownership marker appears after the optimistic snapshot', async () => {
    f.seed({}, { epoch: 2 });
    createMailbox();
    const before = f.row();
    const racing = f.afterPolicyRead(() => {
      expect(f.raw.inTransaction).toBe(false);
      f.raw.exec("INSERT INTO flow_retry_requests VALUES ('flow', 'v2_managed')");
    });

    expect(await new FlowRunRepository(racing.db).updateCompletionOutcome('flow', completion(2))).toBe('rejected');
    expect(racing.hit()).toBe(true);
    expect(f.row()).toEqual(before);
  });

  it('does not treat an unexpected mailbox read failure as missing old schema', async () => {
    f.seed();
    f.raw.exec('CREATE TABLE flow_retry_requests (flow_id TEXT)');
    const before = f.row();

    await expect(f.repo.updateCurrentPhase('flow', 'P2')).rejects.toThrow(/no such column: status/);
    await expect(f.repo.updateCompletionOutcome('flow', completion())).rejects.toThrow(/no such column: status/);
    expect(f.row()).toEqual(before);
  });
});

describe('ordinary legacy parent writes', () => {
  it.each(writes)('still accepts $path with the original mailbox and no owner for this run', async ({ write, allowed }) => {
    f.seed({}, { epoch: 2 });
    createMailbox();
    f.raw.exec(`INSERT INTO flow_retry_requests VALUES ('flow', 'pending'), ('flow', 'v2_rejected'), ('other-flow', 'v2_managed')`);

    expect(await write(f.repo, 2)).toBe(allowed);
  });

  it.each(writes)('still accepts $path with neither the mailbox nor retry_epoch', async ({ write, allowed }) => {
    f.seed();
    f.raw.exec('ALTER TABLE flow_runs DROP COLUMN retry_epoch');

    expect(await write(f.repo)).toBe(allowed);
  });
});

it.each([false, true])('keeps offline analysis metadata writable without changing execution state (audited owner: %s)', async owned => {
  f.seed({}, { status: 'succeeded', epoch: owned ? 2 : 0 });
  f.raw.exec(`ALTER TABLE flow_runs ADD COLUMN evolution_analysis_status TEXT;
    ALTER TABLE flow_runs ADD COLUMN evolution_analyzed_at INTEGER`);
  if (owned) {
    createMailbox();
    f.raw.exec("INSERT INTO flow_retry_requests VALUES ('flow', 'v2_managed')");
  }
  const before = f.row();
  for (const [status, analyzedAt] of [['analyzing', NOW_SECONDS], ['completed', NOW_SECONDS], ['failed', null]] as const) {
    expect(await f.repo.updateAnalysisStatus('flow', status)).toBe(true);
    expect(f.row()).toEqual({ ...before, evolution_analysis_status: status, evolution_analyzed_at: analyzedAt, gmt_modified: NOW_SECONDS });
  }
  if (owned) expect(f.raw.prepare('SELECT * FROM flow_retry_requests').all()).toEqual([{ flow_id: 'flow', status: 'v2_managed' }]);
});
