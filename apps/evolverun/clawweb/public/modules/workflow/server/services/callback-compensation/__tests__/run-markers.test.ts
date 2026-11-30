import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { fixture, type Fixture } from './fixture.js';

let f: Fixture;
beforeEach(() => {
  f = fixture(); f.run('flow-1', { env: 'prod' });
  f.config('callback-string-id', { notify_on: '["workflow_succeeded","workflow_failed","workflow_cancelled"]' });
});
afterEach(async () => { await f.close(); });

describe('run-purpose labels are not deployment authority', () => {
  it.each(['succeeded', 'cancelled'])('compensates a prod-labelled %s run in a pre deployment', async status => {
    f.raw.prepare('UPDATE flow_runs SET status=?').run(status);
    const { preview, input, service } = await f.selected();
    expect(preview.environment).toBe('pre');
    expect(preview.items[0]).toMatchObject({ status: 'eligible', reasons: ['NO_TERMINAL_CALLBACK_LOG'] });
    expect(await service.execute('wf', 'admin', input)).toMatchObject({ state: 'received', auditPending: false });
    expect(f.calls).toHaveLength(1);
    expect(JSON.parse(f.calls[0].rawBody)).toMatchObject({ status, ext_info: { flow_runs: { status } } });
  });
  // Labels are not an authorization input: exercise every label class and
  // terminal event without repeating their status-independent Cartesian product.
  it.each([
    { env: null, notifyEvent: 'workflow_succeeded' },
    { env: 'prod', notifyEvent: 'workflow_failed' },
    { env: 'test', notifyEvent: 'workflow_cancelled' },
    { env: 'custom', notifyEvent: 'workflow_succeeded' },
  ])
    ('terminal log $notifyEvent blocks label $env for every receiver', async ({ env, notifyEvent }) => {
    f.raw.prepare('UPDATE flow_runs SET env=?').run(env);
    f.log({ notify_event: notifyEvent, status: 'unknown', config_id: 'unrelated-config' });
    const { preview, input, service } = await f.selected();
    expect(preview.items[0]).toMatchObject({ status: 'delivered', reasons: ['CALLBACK_LOG_EXISTS'] });
    await expect(service.execute('wf', 'admin', input)).rejects.toMatchObject({ code: 'CALLBACK_LOG_EXISTS' });
    expect(f.calls).toHaveLength(0);
  });
  it.each([null, 'test', 'custom'])('label drift to %j invalidates the fingerprint, not deployment authority', async env => {
    const { input, service } = await f.selected();
    f.raw.prepare('UPDATE flow_runs SET env=?').run(env);
    await expect(service.execute('wf', 'admin', input)).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    expect(f.calls).toHaveLength(0);
  });
});
