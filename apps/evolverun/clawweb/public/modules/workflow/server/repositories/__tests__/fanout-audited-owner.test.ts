// @vitest-environment node
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { FanoutStateRepository, type FanoutChildStart } from '../fanout-state-repository.js';
import { childInput, fixture, group } from './fanout-state-fixture.js';

let f: ReturnType<typeof fixture>;
let repo: FanoutStateRepository;
beforeEach(() => {
  f = fixture();
  repo = new FanoutStateRepository(f.db);
  f.raw.exec('CREATE TABLE flow_retry_requests (flow_id TEXT, status TEXT)');
});
afterEach(async () => { await f.db.close(); });

const snapshot = () => ({
  runs: f.raw.prepare('SELECT * FROM flow_runs ORDER BY flow_id').all(),
  links: f.raw.prepare('SELECT * FROM flow_run_links ORDER BY child_flow_id').all(),
});
const own = (flowId: string) => f.raw.prepare("INSERT INTO flow_retry_requests VALUES (?, 'v2_managed')").run(flowId);
const ownershipConflict = { statusCode: 409, code: 'AUDITED_RETRY_OWNS_RUN' };
const save = (expectedRevision: number | null = null) => repo.saveGroup('parent', 'fanout', {
  group: { ...group(), revision: expectedRevision === null ? 0 : expectedRevision + 1 }, expectedRevision,
});
const start = () => repo.startOrGetChild('parent', 'child-fanout', childInput() as FanoutChildStart);

it('checks ownership after entering the group-save transaction, even for a first group without a claim', async () => {
  const transaction = f.db.transaction.bind(f.db);
  const lock = vi.spyOn(f.db, 'transaction').mockImplementationOnce(write => {
    own('parent'); // Another writer won just before this transaction begins.
    return transaction(write);
  });
  const before = snapshot();
  await expect(save()).rejects.toMatchObject(ownershipConflict);
  expect(lock).toHaveBeenCalledOnce();
  expect(snapshot()).toEqual(before);
});

it.each([null, 0])('rejects ordinary or stale group revisions (expected revision %s) for an owned parent', async expected => {
  await save();
  own('parent');
  const before = snapshot();
  await expect(save(expected)).rejects.toMatchObject(ownershipConflict);
  expect(await repo.getGroup('parent', 'fanout')).toEqual({ group: group(), parentStatus: 'running' });
  expect(snapshot()).toEqual(before);
});

it('does not grant a queued child a one-shot dispatch claim under an owned parent', async () => {
  const queued = group();
  queued.children[0].status = 'queued';
  await repo.saveGroup('parent', 'fanout', { group: queued, expectedRevision: null });
  own('parent');
  const before = snapshot();
  const claimed = structuredClone(queued);
  claimed.revision = 1;
  claimed.children[0].status = 'dispatch_pending';
  claimed.children[0].dispatchClaimToken = 'one-shot-token';
  claimed.cleanupPendingChildIds = ['child-fanout'];
  await expect(repo.saveGroup('parent', 'fanout', { group: claimed, expectedRevision: 0 })).rejects.toMatchObject(ownershipConflict);
  expect(snapshot()).toEqual(before);
});

it('rejects legacy creation and does not persist the child or its link when the parent is owned', async () => {
  await save();
  own('parent');
  const before = snapshot();
  await expect(start()).rejects.toMatchObject(ownershipConflict);
  expect(snapshot()).toEqual(before);
});

it.each(['parent', 'child-fanout'])('rejects managed start replay and checkpoints when %s is owned', async owner => {
  await save();
  const { run } = await start();
  own(owner);
  // An ordinary legacy start replay would repair the missing trusted link.
  f.raw.exec('DELETE FROM flow_run_links');
  const before = snapshot();
  await expect(start()).rejects.toMatchObject(ownershipConflict);
  for (const firstStart of [false, true]) {
    await expect(repo.checkpointChild('parent', run.flowId, {
      expectedRevision: run.revision,
      stateJson: { ...run.stateJson, _fanoutStarted: firstStart },
      status: firstStart ? 'running' : 'succeeded',
    })).rejects.toMatchObject(ownershipConflict);
  }
  expect(await repo.getChild('parent', run.flowId)).toEqual(run);
  expect(snapshot()).toEqual(before);
});

it('does not block an ordinary group and managed child on unrelated or rejected retries', async () => {
  own('other');
  f.raw.exec("INSERT INTO flow_retry_requests VALUES ('parent', 'v2_rejected'), ('child-fanout', 'pending')");
  await expect(save()).resolves.toMatchObject({ group: { revision: 0 } });
  const { run } = await start();
  await expect(repo.checkpointChild('parent', run.flowId, {
    expectedRevision: run.revision, stateJson: run.stateJson, status: 'succeeded',
  })).resolves.toMatchObject({ status: 'succeeded', revision: 2 });
});
