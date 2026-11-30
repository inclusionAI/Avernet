import { createHmac } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { fixture, type Fixture, NOW } from './fixture.js';

let f: Fixture;
const events = ['workflow_succeeded', 'workflow_failed', 'workflow_cancelled'];
const statuses = [
  { runStatus: 'succeeded', status: 'succeeded', notifyEvent: 'workflow_succeeded' },
  { runStatus: 'completed', status: 'succeeded', notifyEvent: 'workflow_succeeded' },
  { runStatus: 'failed', status: 'failed', notifyEvent: 'workflow_failed' },
  { runStatus: 'cancelled', status: 'cancelled', notifyEvent: 'workflow_cancelled' },
  { runStatus: 'canceled', status: 'cancelled', notifyEvent: 'workflow_cancelled' },
  { runStatus: 'aborted', status: 'cancelled', notifyEvent: 'workflow_cancelled' },
];
const input = { configId: 'callback-string-id', flowIds: ['flow-1'] };
beforeEach(() => { f = fixture(); f.config('callback-string-id', { notify_on: JSON.stringify(events) }); });
afterEach(async () => { await f.close(); });

function run(runStatus: string, result: string | null = null) {
  f.run('flow-1', { status: runStatus, result_json: result });
}

const createInput = (preview: { previewId: string; items: { itemId: string }[] }) => ({
  previewId: preview.previewId, itemIds: preview.items.map(item => item.itemId),
  reason: 'Reviewed terminal notification recovery', requestKey: 'terminal-request-key',
});

describe('terminal callback status/event contract', () => {
  it.each(statuses)('maps $runStatus to $status / $notifyEvent through preview, delivery and audit', async expected => {
    run(expected.runStatus, expected.status === 'succeeded' ? '{}' : null);
    const before = { runs: f.raw.prepare('SELECT * FROM flow_runs').all(), nodes: f.raw.prepare('SELECT * FROM node_executions').all() };
    const { service, preview, batch } = await f.queued();
    const identity = { runStatus: expected.runStatus, notifyEvent: expected.notifyEvent };
    expect(preview.items[0]).toMatchObject({ ...identity, status: 'eligible', reasons: ['NO_TERMINAL_CALLBACK_LOG'],
      payload: { status: expected.status, ext_info: { flow_runs: { status: expected.runStatus } } } });
    expect(batch.items[0]).toMatchObject({ ...identity, state: 'queued' });
    for (const table of ['workflow_callback_compensation_previews', 'workflow_callback_compensation_items']) {
      const row = f.raw.prepare(`SELECT frozen_cipher FROM ${table}`).get() as { frozen_cipher: string };
      const frozen = JSON.parse(row.frozen_cipher);
      expect(table.endsWith('previews') ? frozen.items[0] : frozen).toMatchObject({ metadataVersion: 2, ...identity });
    }
    await service.tick(); await service.tick();
    expect(f.calls).toHaveLength(1);
    expect(JSON.parse(f.calls[0].rawBody)).toMatchObject({ status: expected.status,
      ext_info: { flow_runs: { status: expected.runStatus, credentials_json: null } } });
    expect((await service.get('wf', 'admin', batch.batchId)).items[0])
      .toMatchObject({ ...identity, state: 'received', auditPending: false });
    expect(f.raw.prepare('SELECT notify_event, status FROM http_callback_logs').all())
      .toEqual([{ notify_event: expected.notifyEvent, status: 'delivered' }]);
    expect({ runs: f.raw.prepare('SELECT * FROM flow_runs').all(), nodes: f.raw.prepare('SELECT * FROM node_executions').all() }).toEqual(before);
  });

  it.each(['failed', 'cancelled', 'canceled', 'aborted'].flatMap(runStatus =>
    [null, '', 'SENSITIVE upstream timed out: error <502>', '{"error": SENSITIVE malformed-json']
      .flatMap(result => [200, 204].map(response => ({ runStatus, result, response })))))
    ('preserves legitimate null/plain-text $runStatus result ($result, HTTP $response) without exposing it in preview', async ({ runStatus, result, response }) => {
    run(runStatus, result); f.outcome(response);
    const { service, preview, batch } = await f.queued();
    expect(preview.items[0]).toMatchObject({ status: 'eligible' });
    expect(JSON.stringify(preview)).not.toContain('SENSITIVE');
    await service.tick();
    expect(JSON.parse(f.calls[0].rawBody).ext_info.flow_runs.result_json).toBe(result);
    expect((await service.get('wf', 'admin', batch.batchId)).items[0])
      .toMatchObject({ state: 'received', reason: 'HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION', httpStatus: response });
    await service.tick(); expect(f.calls).toHaveLength(1);
  });

  it.each(['succeeded', 'completed'].flatMap(runStatus =>
    [null, '', 'plain text error', '{"malformed":'].map(result => ({ runStatus, result }))))
    ('retains successful $runStatus result validation ($result)', async ({ runStatus, result }) => {
    run(runStatus, result);
    const service = f.service(); const preview = await service.preview('wf', 'admin', input);
    expect(preview.items[0]).toMatchObject({ status: 'review', reasons: [result === null ? 'RESULT_MISSING' : 'INVALID_RUN_JSON'] });
    await expect(service.create('wf', 'admin', createInput(preview))).rejects.toMatchObject({ code: 'SELECTION_NOT_ELIGIBLE' });
    expect(f.calls).toHaveLength(0);
  });

  it.each(statuses.flatMap(status => events.map(subscribed => ({ ...status, subscribed }))))
    ('requires actual mapped event $notifyEvent for $runStatus (subscription: $subscribed)', async ({ runStatus, status, notifyEvent, subscribed }) => {
    run(runStatus, status === 'succeeded' ? '{}' : null);
    f.raw.prepare('UPDATE http_callback_configs SET notify_on = ?').run(JSON.stringify([subscribed]));
    const service = f.service();
    const preview = await service.preview('wf', 'admin', input);
    expect(preview.items[0]).toMatchObject({ runStatus, notifyEvent,
      status: subscribed === notifyEvent ? 'eligible' : 'review',
      reasons: [subscribed === notifyEvent ? 'NO_TERMINAL_CALLBACK_LOG' : 'TERMINAL_EVENT_NOT_SUBSCRIBED'] });
    if (subscribed !== notifyEvent) {
      await expect(service.create('wf', 'admin', createInput(preview))).rejects.toMatchObject({ code: 'SELECTION_NOT_ELIGIBLE' });
      expect(f.calls).toHaveLength(0);
    }
  });

  it('filters a mixed preview item-by-item, not by one batch-wide success subscription', async () => {
    for (const row of statuses) f.run(row.runStatus, { status: row.runStatus, result_json: row.status === 'succeeded' ? '{}' : null });
    f.raw.prepare('UPDATE http_callback_configs SET notify_on = ?').run('["workflow_failed","workflow_cancelled"]');
    const service = f.service();
    const preview = await service.preview('wf', 'admin', { ...input, flowIds: statuses.map(row => row.runStatus) });
    expect(preview.items.filter(item => item.status === 'eligible').map(item => item.runStatus))
      .toEqual(['failed', 'cancelled', 'canceled', 'aborted']);
    const selected = { ...preview, items: preview.items.filter(item => item.status === 'eligible') };
    const batch = await service.create('wf', 'admin', createInput(selected));
    await service.tick();
    expect((await service.get('wf', 'admin', batch.batchId)).counts).toMatchObject({ received: 4, auditPending: 0 });
    expect(f.calls.map(call => JSON.parse(call.rawBody).status)).toEqual(['failed', 'cancelled', 'cancelled', 'cancelled']);
  });

  it('signs every exact canonical payload in a mixed batch and audits only the three supported events', async () => {
    const url = 'https://cortex.example.test/SENSITIVE?token=TEST-TOKEN';
    f.raw.prepare('UPDATE http_callback_configs SET url = ?, include_node_output = 1').run(url);
    for (const row of statuses) f.run(row.runStatus, { status: row.runStatus, result_json: row.status === 'succeeded' ? '{}' : 'error text' });
    const { service, preview, batch } = await f.queued(f.service(), statuses.map(row => row.runStatus));
    expect(JSON.stringify([preview, batch])).not.toMatch(/SENSITIVE|TEST-TOKEN|error text/);
    await service.tick(); await service.tick();
    expect(f.calls).toHaveLength(6);
    for (const [index, call] of f.calls.entries()) {
      const expected = statuses[index];
      expect(call).toMatchObject({ url, redirect: 'error' });
      expect(call.headers).toMatchObject({ 'X-Callback-Config-Id': 'callback-string-id', 'X-Callback-Timestamp': String(NOW),
        'X-Callback-Signature-256': `sha256=${createHmac('sha256', 'TEST-TOKEN').update(`${NOW}.${call.rawBody}`).digest('hex')}` });
      expect(JSON.parse(call.rawBody)).toMatchObject({ flow_id: expected.runStatus, status: expected.status,
        ext_info: { flow_runs: { status: expected.runStatus, credentials_json: null },
          node_executions: [{ output_json: '{"output":"SENSITIVE-OUTPUT"}' }] } });
    }
    const logs = f.raw.prepare('SELECT flow_id, notify_event, callback_url, request_body, request_headers, response_body FROM http_callback_logs ORDER BY id').all();
    expect(logs).toEqual(statuses.map(row => ({ flow_id: row.runStatus, notify_event: row.notifyEvent,
      callback_url: 'https://cortex.example.test', request_body: null, request_headers: null, response_body: null })));
    expect((await service.get('wf', 'admin', batch.batchId)).counts).toMatchObject({ received: 6, auditPending: 0 });
  });

  it.each(['running', 'waiting', 'blocked', 'queued', 'pending', 'timed_out', 'rejected', 'skipped', 'Succeeded', 'succeeded '])
    ('does not invent a callback for nonterminal/fanout-only %s', async runStatus => {
    run(runStatus);
    const preview = await f.service().preview('wf', 'admin', input);
    expect(preview.items[0]).toMatchObject({ runStatus, status: 'ineligible' });
    expect(preview.items[0].reasons).toContain('NOT_TERMINAL');
    expect(preview.items[0]).not.toHaveProperty('notifyEvent');
  });

  it('omits optional string/event fields rather than emitting null for a corrupt database status', async () => {
    f.run('flow-1', { status: null, result_json: null });
    const preview = await f.service().preview('wf', 'admin', input);
    expect(preview.items[0].status).toBe('ineligible');
    expect(preview.items[0]).not.toHaveProperty('runStatus');
    expect(preview.items[0]).not.toHaveProperty('notifyEvent');
    expect(f.calls).toHaveLength(0);
  });

  it.each(['failed', 'cancelled'].flatMap(runStatus => [
    { changes: { input_json: 'invalid' }, reason: 'INVALID_RUN_JSON' },
    { changes: { params_json: 'invalid' }, reason: 'INVALID_RUN_JSON' },
    { changes: { completed_at: null }, reason: 'COMPLETION_TIME_MISSING' },
    { changes: { retry_epoch: null }, reason: 'RETRY_EPOCH_UNVERIFIED' },
    { changes: { state_json: '{"_fanout":{}}' }, reason: 'FANOUT_REQUIRES_REVIEW' },
  ].map(test => ({ runStatus, ...test }))))('retains $runStatus safety guard $reason', async ({ runStatus, changes, reason }) => {
    f.run('flow-1', { status: runStatus, result_json: null, ...changes });
    expect((await f.service().preview('wf', 'admin', input)).items[0]).toMatchObject({ status: 'review', reasons: [reason] });
  });
});

describe('any workflow/run terminal callback row blocks compensation', () => {
  it.each(statuses.flatMap(status => events.map(existing => ({ ...status, existing }))))
    ('$existing blocks $runStatus regardless of event/config/URL/row status', async ({ runStatus, status, existing }) => {
    run(runStatus, status === 'succeeded' ? '{}' : null);
    f.log({ notify_event: existing, status: 'suppressed', config_id: 'deleted-config', node_id: 'old-node',
      callback_source: 'node-level', callback_url: 'https://different.example.test' });
    expect((await f.service().preview('wf', 'admin', input)).items[0])
      .toMatchObject({ status: 'delivered', reasons: ['CALLBACK_LOG_EXISTS'] });
    expect(f.calls).toHaveLength(0);
  });

  it.each(['workflow_started', 'node_started', 'node_succeeded', 'node_failed', 'node_skipped'])
    ('start/node event %s and unrelated workflow/run terminal rows do not block', async notifyEvent => {
    run('failed');
    f.log({ notify_event: notifyEvent });
    f.log({ workflow_id: 'other-workflow', notify_event: 'workflow_failed' });
    f.log({ flow_id: 'other-run', notify_event: 'workflow_cancelled' });
    const { service } = await f.queued();
    await service.tick();
    expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT notify_event FROM http_callback_logs ORDER BY id DESC LIMIT 1').get())
      .toEqual({ notify_event: 'workflow_failed' });
  });

  it.each(['failed', 'cancelled'].flatMap(runStatus => events.flatMap(notifyEvent =>
    ['create', 'worker'].map(phase => ({ runStatus, notifyEvent, phase })))))
    ('late $notifyEvent at $phase blocks $runStatus without HTTP or duplicate audit', async ({ runStatus, notifyEvent, phase }) => {
    run(runStatus);
    const service = f.service(); const preview = await service.preview('wf', 'admin', input);
    const batch = phase === 'worker' ? await service.create('wf', 'admin', createInput(preview)) : null;
    f.log({ notify_event: notifyEvent, status: 'failed', config_id: 'deleted-config', callback_url: 'https://other.example.test' });
    if (batch) {
      await service.tick(); await service.tick();
      expect((await service.get('wf', 'admin', batch.batchId)).items[0])
        .toMatchObject({ state: 'skipped', reason: 'CALLBACK_LOG_EXISTS', auditPending: false });
    } else {
      await expect(service.create('wf', 'admin', createInput(preview))).rejects.toMatchObject({ code: 'CALLBACK_LOG_EXISTS' });
      expect(f.raw.prepare('SELECT COUNT(*) n FROM workflow_callback_compensation_batches').get()).toEqual({ n: 0 });
    }
    expect(f.calls).toHaveLength(0);
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 1 });
  });
});
