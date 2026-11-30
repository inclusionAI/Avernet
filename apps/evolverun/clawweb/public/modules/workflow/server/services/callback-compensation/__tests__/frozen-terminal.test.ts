import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { CallbackCompensationSource } from '../../../repositories/callback-compensation-source.js';
import { fixture, type Fixture } from './fixture.js';

let f: Fixture;
const events = '["workflow_succeeded","workflow_failed","workflow_cancelled"]';
const input = { configId: 'callback-string-id', flowIds: ['flow-1'] };
beforeEach(() => { f = fixture(); f.config('callback-string-id', { notify_on: events }); });
afterEach(async () => { await f.close(); });

function itemMetadata(change: (value: Record<string, unknown>) => void) {
  const row = f.raw.prepare('SELECT frozen_cipher FROM workflow_callback_compensation_items WHERE flow_id = ?')
    .get('flow-1') as { frozen_cipher: string };
  const value = JSON.parse(row.frozen_cipher); change(value);
  f.raw.prepare('UPDATE workflow_callback_compensation_items SET frozen_cipher = ? WHERE flow_id = ?').run(JSON.stringify(value), 'flow-1');
}
function previewMetadata(previewId: string, change: (value: Record<string, unknown>) => void) {
  const row = f.raw.prepare('SELECT frozen_cipher FROM workflow_callback_compensation_previews WHERE preview_id = ?')
    .get(previewId) as { frozen_cipher: string };
  const value = JSON.parse(row.frozen_cipher); change(value.items[0]);
  f.raw.prepare('UPDATE workflow_callback_compensation_previews SET frozen_cipher = ? WHERE preview_id = ?').run(JSON.stringify(value), previewId);
}
function legacy(value: Record<string, unknown>) {
  delete value.metadataVersion; delete value.runStatus; delete value.notifyEvent;
}
const createInput = (preview: { previewId: string; items: { itemId: string }[] }) => ({
  previewId: preview.previewId, itemIds: preview.items.map(item => item.itemId),
  reason: 'Reviewed frozen terminal metadata recovery', requestKey: 'frozen-terminal-request',
});
const invalid = [
  { label: 'new version missing both fields', change: (v: Record<string, unknown>) => { delete v.runStatus; delete v.notifyEvent; } },
  { label: 'new version missing status', change: (v: Record<string, unknown>) => { delete v.runStatus; } },
  { label: 'new version missing event', change: (v: Record<string, unknown>) => { delete v.notifyEvent; } },
  { label: 'contradictory pair', change: (v: Record<string, unknown>) => { v.notifyEvent = 'workflow_succeeded'; } },
  { label: 'invented event', change: (v: Record<string, unknown>) => { v.notifyEvent = 'workflow_completed'; } },
  { label: 'nonterminal status', change: (v: Record<string, unknown>) => { v.runStatus = 'running'; } },
  { label: 'null fields', change: (v: Record<string, unknown>) => { v.runStatus = null; v.notifyEvent = null; } },
  { label: 'unknown metadata version', change: (v: Record<string, unknown>) => { v.metadataVersion = 3; } },
  { label: 'unversioned partial event', change: (v: Record<string, unknown>) => { delete v.metadataVersion; delete v.runStatus; } },
  { label: 'unversioned partial status', change: (v: Record<string, unknown>) => { delete v.metadataVersion; delete v.notifyEvent; } },
  { label: 'unversioned contradictory pair', change: (v: Record<string, unknown>) => { delete v.metadataVersion; v.notifyEvent = 'workflow_succeeded'; } },
];

function blockAudit() {
  f.raw.exec("CREATE TRIGGER fail_audit BEFORE INSERT ON http_callback_logs BEGIN SELECT RAISE(ABORT, 'audit failure'); END");
}

describe('frozen terminal metadata validation', () => {
  it.each(invalid)('create rejects $label, never treating malformed fields as legacy success', async ({ change }) => {
    f.run('flow-1', { status: 'failed', result_json: null });
    const service = f.service(); const preview = await service.preview('wf', 'admin', input);
    previewMetadata(preview.previewId, change);
    await expect(service.create('wf', 'admin', createInput(preview))).rejects.toMatchObject({ code: 'FROZEN_SNAPSHOT_INVALID' });
    expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_batches').get()).toEqual({ n: 0 });
    expect(f.calls).toHaveLength(0);
  });

  it.each(invalid)('worker skips $label but get keeps its row visible', async ({ change }) => {
    f.run('flow-1', { status: 'failed', result_json: null });
    const { service, batch } = await f.queued();
    itemMetadata(change);
    const unreadable = await service.get('wf', 'admin', batch.batchId);
    expect(unreadable.items[0]).toMatchObject({ flowId: 'flow-1', state: 'queued' });
    expect(unreadable.items[0]).not.toHaveProperty('runStatus');
    expect(unreadable.items[0]).not.toHaveProperty('notifyEvent');
    await service.tick(); await service.tick();
    expect((await service.get('wf', 'admin', batch.batchId)).items[0])
      .toMatchObject({ flowId: 'flow-1', state: 'skipped', reason: 'FROZEN_SNAPSHOT_INVALID', auditPending: false });
    expect(f.calls).toHaveLength(0);
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 0 });
  });

  it.each(['create', 'worker'])('valid pair must still match snapshot status at %s', async phase => {
    f.run('flow-1', { status: 'failed', result_json: null });
    const service = f.service(); const preview = await service.preview('wf', 'admin', input);
    const change = (value: Record<string, unknown>) => { value.runStatus = 'cancelled'; value.notifyEvent = 'workflow_cancelled'; };
    if (phase === 'create') {
      previewMetadata(preview.previewId, change);
      await expect(service.create('wf', 'admin', createInput(preview))).rejects.toMatchObject({ code: 'RUN_SNAPSHOT_DRIFT' });
    } else {
      const batch = await service.create('wf', 'admin', createInput(preview)); itemMetadata(change);
      await service.tick();
      expect((await service.get('wf', 'admin', batch.batchId)).items[0]).toMatchObject({ state: 'skipped', reason: 'RUN_SNAPSHOT_DRIFT' });
    }
    expect(f.calls).toHaveLength(0);
  });

  it.each([
    { from: 'failed', to: 'cancelled' }, { from: 'cancelled', to: 'failed' },
    { from: 'completed', to: 'succeeded' }, { from: 'aborted', to: 'cancelled' },
  ].flatMap(change => ['create', 'worker'].map(phase => ({ ...change, phase }))))
    ('blocks live $from → $to drift at $phase even if both are terminal or aliases', async ({ from, to, phase }) => {
    f.run('flow-1', { status: from, result_json: from === 'completed' ? '{}' : null });
    const service = f.service(); const preview = await service.preview('wf', 'admin', input);
    const batch = phase === 'worker' ? await service.create('wf', 'admin', createInput(preview)) : null;
    f.raw.prepare('UPDATE flow_runs SET status = ?').run(to);
    if (batch) {
      await service.tick();
      expect((await service.get('wf', 'admin', batch.batchId)).items[0]).toMatchObject({ runStatus: from, state: 'skipped', reason: 'RUN_SNAPSHOT_DRIFT' });
    } else await expect(service.create('wf', 'admin', createInput(preview))).rejects.toMatchObject({ code: 'RUN_SNAPSHOT_DRIFT' });
    expect(f.calls).toHaveLength(0);
  });

  it.each(invalid)('new records with $label are quarantined after an attempt; get and healthy work survive', async ({ change }) => {
    f.run('flow-1', { status: 'failed', result_json: null });
    const { service, batch } = await f.queued(); blockAudit();
    await expect(service.tick()).rejects.toThrow('audit failure');
    f.raw.exec('DROP TRIGGER fail_audit');
    itemMetadata(change);
    f.run('flow-2'); const next = await service.preview('wf', 'admin', { ...input, flowIds: ['flow-2'] });
    const healthy = await service.create('wf', 'admin', { ...createInput(next), requestKey: 'healthy-after-corrupt-audit' });
    await expect(service.tick()).rejects.toMatchObject({ code: 'FROZEN_SNAPSHOT_INVALID' });
    const corrupt = (await service.get('wf', 'admin', batch.batchId)).items[0];
    expect(corrupt).toMatchObject({ state: 'received', reason: 'FROZEN_SNAPSHOT_INVALID', auditPending: true });
    expect(corrupt).not.toHaveProperty('notifyEvent');
    expect((await service.get('wf', 'admin', healthy.batchId)).items[0]).toMatchObject({ state: 'received', auditPending: false });
    await service.tick();
    expect(f.calls.map(call => JSON.parse(call.rawBody).flow_id)).toEqual(['flow-1', 'flow-2']);
    expect(f.raw.prepare('SELECT flow_id, notify_event FROM http_callback_logs').all())
      .toEqual([{ flow_id: 'flow-2', notify_event: 'workflow_succeeded' }]);
  });
});

describe('legacy unversioned JSON metadata stays success-only', () => {
  it('creates a new versioned succeeded item from a valid historical preview', async () => {
    f.run(); const service = f.service(); const preview = await service.preview('wf', 'admin', input);
    previewMetadata(preview.previewId, legacy);
    const batch = await service.create('wf', 'admin', createInput(preview));
    expect(batch.items[0]).toMatchObject({ runStatus: 'succeeded', notifyEvent: 'workflow_succeeded' });
    const row = f.raw.prepare('SELECT frozen_cipher FROM workflow_callback_compensation_items').get() as { frozen_cipher: string };
    expect(JSON.parse(row.frozen_cipher)).toMatchObject({ metadataVersion: 2, runStatus: 'succeeded', notifyEvent: 'workflow_succeeded' });
    await service.tick(); expect(f.calls).toHaveLength(1);
  });

  it('executes a valid historical queued item after restart without guessing the event from live state', async () => {
    f.run(); const { service, batch } = await f.queued(); itemMetadata(legacy); await service.close();
    const restarted = f.service(); await restarted.tick(); await restarted.tick();
    expect((await restarted.get('wf', 'admin', batch.batchId)).items[0])
      .toMatchObject({ runStatus: 'succeeded', notifyEvent: 'workflow_succeeded', state: 'received', auditPending: false });
    expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT notify_event FROM http_callback_logs').all()).toEqual([{ notify_event: 'workflow_succeeded' }]);
  });

  it('does not reinterpret legacy success metadata as a failed run even with an updated hash', async () => {
    f.run(); const { service, batch } = await f.queued(); itemMetadata(legacy);
    f.raw.exec("UPDATE flow_runs SET status = 'failed', result_json = NULL");
    const snapshot = (await new CallbackCompensationSource(f.db).snapshot('wf', 'flow-1'))!;
    itemMetadata(value => { value.snapshotHash = snapshot.snapshotHash; });
    await service.tick();
    expect((await service.get('wf', 'admin', batch.batchId)).items[0])
      .toMatchObject({ runStatus: 'succeeded', notifyEvent: 'workflow_succeeded', state: 'skipped', reason: 'RUN_SNAPSHOT_DRIFT' });
    expect(f.calls).toHaveLength(0);
  });

  it.each([204, 503])('repairs historical success-only audit after live run drift (%i) without POST again', async response => {
    f.run(); const { service, batch } = await f.queued(); itemMetadata(legacy); blockAudit(); f.outcome(response);
    await expect(service.tick()).rejects.toThrow('audit failure'); expect(f.calls).toHaveLength(1);
    f.raw.exec("DROP TRIGGER fail_audit; UPDATE flow_runs SET status = 'failed', result_json = 'timed out'");
    await service.close(); const restarted = f.service(); await restarted.tick(); await restarted.tick();
    expect((await restarted.get('wf', 'admin', batch.batchId)).items[0])
      .toMatchObject({ runStatus: 'succeeded', notifyEvent: 'workflow_succeeded', state: response === 204 ? 'received' : 'unknown', auditPending: false });
    expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT notify_event FROM http_callback_logs').all()).toEqual([{ notify_event: 'workflow_succeeded' }]);
  });
});

describe('audit repair is based on the frozen event, never a live run', () => {
  it.each([
    { runStatus: 'succeeded', notifyEvent: 'workflow_succeeded' },
    { runStatus: 'completed', notifyEvent: 'workflow_succeeded' },
    { runStatus: 'failed', notifyEvent: 'workflow_failed' },
    { runStatus: 'cancelled', notifyEvent: 'workflow_cancelled' },
    { runStatus: 'canceled', notifyEvent: 'workflow_cancelled' },
    { runStatus: 'aborted', notifyEvent: 'workflow_cancelled' },
  ].flatMap(row => [204, 503].map(response => ({ ...row, response }))))
    ('retains $runStatus / $notifyEvent outcome $response through retry/config/node drift and restart', async ({ runStatus, notifyEvent, response }) => {
    f.run('flow-1', { status: runStatus, result_json: notifyEvent === 'workflow_succeeded' ? '{}' : 'error text' });
    const { service, batch } = await f.queued(); blockAudit(); f.outcome(response);
    await expect(service.tick()).rejects.toThrow('audit failure');
    expect(f.calls).toHaveLength(1);
    expect((await service.get('wf', 'admin', batch.batchId)).items[0]).toMatchObject({ runStatus, notifyEvent, auditPending: true });
    f.raw.exec(`DROP TRIGGER fail_audit;
      UPDATE flow_runs SET status = 'running', retry_epoch = retry_epoch + 1, result_json = NULL;
      UPDATE node_executions SET status = 'running', output_json = NULL;
      DELETE FROM http_callback_configs`);
    await service.close(); const restarted = f.service(); const peer = f.service();
    await Promise.all([restarted.tick(), peer.tick()]); await restarted.tick();
    expect((await restarted.get('wf', 'admin', batch.batchId)).items[0]).toMatchObject({ runStatus, notifyEvent,
      state: response === 204 ? 'received' : 'unknown', httpStatus: response, auditPending: false });
    expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT notify_event, response_status_code, status FROM http_callback_logs').all())
      .toEqual([{ notify_event: notifyEvent, response_status_code: response, status: response === 204 ? 'delivered' : 'unknown' }]);
  });
});
