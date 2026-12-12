import { runActionId, runActionScope, RunActionContractError } from '@/domain/taskEscortParity/runActions';

describe('exact Run action domain', () => {
  it('snapshots explicit scope without trimming, normalizing or consulting identity stores', () => {
    const scope = { userId: 'Alice', workflowId: 'wf/a', runId: 'run ?/#&' };
    const snapshot = runActionScope(scope);
    scope.runId = 'other';
    expect(snapshot).toEqual({ userId: 'Alice', workflowId: 'wf/a', runId: 'run ?/#&' });
    expect(Object.isFrozen(snapshot)).toBe(true);
  });
  it.each(['', ' ', ' alice', 'alice ', 'a\nb', 'a\rb', 'a\0b', '.', '..', '\ud800', 'x'.repeat(1025)])('rejects invalid IDs %j', value => {
    expect(() => runActionId(value)).toThrow(RunActionContractError);
  });
  it.each(['userId', 'workflowId', 'runId'])('requires %s independently', key => {
    expect(() => runActionScope({ userId: 'u', workflowId: 'w', runId: 'r', [key]: '' })).toThrow(RunActionContractError);
  });
  it('distinguishes local/preflight contract rejection from unverified post-dispatch receipts', () => {
    expect(new RunActionContractError('before')).toMatchObject({ status: 409, dispatched: false, unknownOutcome: false });
    const raw = { ok: true };
    const failure = new RunActionContractError('after', { dispatched: true, data: raw });
    expect(failure).toMatchObject({ dispatched: true, unknownOutcome: true, code: 'RUN_ACTION_CONTRACT_INVALID' });
    expect(failure.status).toBeUndefined();
    expect(failure.data).toBe(raw);
  });
});
