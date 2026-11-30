import { createHmac } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { fixture, type Fixture, NOW, range } from './fixture.js';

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
function run(runStatus: string, result: string | null = null) { f.run('flow-1', { status: runStatus, result_json: result }); }

describe('terminal callback payload, signature and compensation log contract', () => {
  it.each(statuses)('maps $runStatus to $status / $notifyEvent through preview, HTTP and existing audit', async expected => {
    run(expected.runStatus, expected.status === 'succeeded' ? '{}' : null);
    const before = { runs: f.raw.prepare('SELECT * FROM flow_runs').all(), nodes: f.raw.prepare('SELECT * FROM node_executions').all() };
    const { service, preview, input: execute } = await f.selected();
    const identity = { runStatus: expected.runStatus, notifyEvent: expected.notifyEvent };
    expect(preview.items[0]).toMatchObject({ ...identity, status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'],
      payload: { status: expected.status, ext_info: { flow_runs: { status: expected.runStatus } } } });
    expect(await service.execute('wf', 'admin', execute)).toMatchObject({ ...identity, state: 'received', auditPending: false });
    await service.tick(); await service.tick(); expect(f.calls).toHaveLength(1);
    expect(JSON.parse(f.calls[0].rawBody)).toMatchObject({ status: expected.status,
      ext_info: { flow_runs: { status: expected.runStatus, credentials_json: null } } });
    expect(f.raw.prepare('SELECT notify_event, status FROM http_callback_logs').all())
      .toEqual([{ notify_event: expected.notifyEvent, status: 'delivered' }]);
    expect({ runs: f.raw.prepare('SELECT * FROM flow_runs').all(), nodes: f.raw.prepare('SELECT * FROM node_executions').all() }).toEqual(before);
  });
  // Pairwise representatives: every status/result pair, with both HTTP receipts
  // represented for every status and result; no repeated full Cartesian sends.
  it.each([
    { runStatus: 'failed', result: null, response: 200 },
    { runStatus: 'failed', result: '', response: 204 },
    { runStatus: 'failed', result: 'SENSITIVE upstream error <502>', response: 200 },
    { runStatus: 'failed', result: '{"error": SENSITIVE malformed-json', response: 204 },
    { runStatus: 'cancelled', result: null, response: 204 },
    { runStatus: 'cancelled', result: '', response: 200 },
    { runStatus: 'cancelled', result: 'SENSITIVE upstream error <502>', response: 204 },
    { runStatus: 'cancelled', result: '{"error": SENSITIVE malformed-json', response: 200 },
    { runStatus: 'canceled', result: null, response: 200 },
    { runStatus: 'canceled', result: '', response: 204 },
    { runStatus: 'canceled', result: 'SENSITIVE upstream error <502>', response: 200 },
    { runStatus: 'canceled', result: '{"error": SENSITIVE malformed-json', response: 204 },
    { runStatus: 'aborted', result: null, response: 204 },
    { runStatus: 'aborted', result: '', response: 200 },
    { runStatus: 'aborted', result: 'SENSITIVE upstream error <502>', response: 204 },
    { runStatus: 'aborted', result: '{"error": SENSITIVE malformed-json', response: 200 },
  ])
    ('preserves legitimate $runStatus result ($result, HTTP $response) without preview exposure', async ({ runStatus, result, response }) => {
    run(runStatus, result); f.outcome(response);
    const { service, preview, input: execute } = await f.selected();
    expect(preview.items[0].status).toBe('eligible'); expect(JSON.stringify(preview)).not.toContain('SENSITIVE');
    expect(await service.execute('wf', 'admin', execute)).toMatchObject({ state: 'received', httpStatus: response });
    expect(JSON.parse(f.calls[0].rawBody).ext_info.flow_runs.result_json).toBe(result);
    await service.tick(); expect(f.calls).toHaveLength(1);
  });
  it.each(['succeeded', 'completed'].flatMap(runStatus =>
    [null, '', 'plain text error', '{"malformed":'].map(result => ({ runStatus, result }))))
    ('retains successful $runStatus result validation ($result)', async ({ runStatus, result }) => {
    run(runStatus, result);
    const { service, preview, input: execute } = await f.selected();
    const reason = result === null ? 'RESULT_MISSING' : 'INVALID_RUN_JSON';
    expect(preview.items[0]).toMatchObject({ status: 'review', reasons: [reason] });
    await expect(service.execute('wf', 'admin', execute)).rejects.toMatchObject({ code: reason }); expect(f.calls).toHaveLength(0);
  });
  // Subscription validation is status-independent. Cover every subscription
  // class and every terminal alias once; exact status/event mapping is above.
  it.each([
    { ...statuses[0], subscribed: [] },
    { ...statuses[1], subscribed: ['workflow_started'] },
    { ...statuses[2], subscribed: ['workflow_succeeded'] },
    { ...statuses[3], subscribed: ['workflow_failed'] },
    { ...statuses[4], subscribed: ['workflow_cancelled'] },
    { ...statuses[5], subscribed: ['workflow_succeeded'] },
  ])
    ('explicitly resends $runStatus regardless of subscription $subscribed', async ({ runStatus, status, notifyEvent, subscribed }) => {
    run(runStatus, status === 'succeeded' ? '{}' : null);
    const notifyOn = JSON.stringify(subscribed);
    f.raw.prepare('UPDATE http_callback_configs SET notify_on = ?').run(notifyOn);
    const { service, preview, input: execute } = await f.selected();
    expect(preview.items[0]).toMatchObject({ runStatus, notifyEvent,
      status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    expect(f.calls).toHaveLength(0);
    expect(await service.execute('wf', 'admin', execute)).toMatchObject({ runStatus, notifyEvent, state: 'received', auditPending: false });
    expect(JSON.parse(f.calls[0].rawBody).status).toBe(status);
    await service.tick(); expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT notify_event, status FROM http_callback_logs').all())
      .toEqual([{ notify_event: notifyEvent, status: 'delivered' }]);
    expect(f.raw.prepare('SELECT notify_on FROM http_callback_configs').get()).toEqual({ notify_on: notifyOn });
  });
  it.each([
    { field: 'enabled', value: 0, reason: 'CONFIG_DISABLED' },
    { field: 'url', value: 'http://cortex.example.test/callback', reason: 'UNSAFE_TARGET' },
    { field: 'url', value: 'https://user:pass@cortex.example.test/callback', reason: 'UNSAFE_TARGET' },
    { field: 'url', value: 'https://cortex.example.test/callback#fragment', reason: 'UNSAFE_TARGET' },
    { field: 'url', value: 'invalid', reason: 'UNSAFE_TARGET' },
    ...['invalid', 'null', '{}', '"workflow_cancelled"'].map(value => ({ field: 'notify_on', value, reason: 'INVALID_SUBSCRIPTION' })),
  ])('retains configuration guard $reason ($field = $value) without a terminal subscription', async ({ field, value, reason }) => {
    run('cancelled'); f.raw.exec("UPDATE http_callback_configs SET notify_on = '[]'");
    f.raw.prepare(`UPDATE http_callback_configs SET ${field} = ?`).run(value);
    const { service, preview, input: execute } = await f.selected();
    expect(preview.items[0]).toMatchObject({ status: 'review', reasons: [reason] });
    await expect(service.execute('wf', 'admin', execute)).rejects.toMatchObject({ code: reason });
    expect(f.calls).toHaveLength(0); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 0 });
  });
  it('signs each exact persisted payload; audits only origin and outcome, never secrets or payloads', async () => {
    const url = 'https://cortex.example.test/SENSITIVE?token=TEST-TOKEN';
    f.raw.prepare('UPDATE http_callback_configs SET url = ?, include_node_output = 1').run(url);
    for (const row of statuses) f.run(row.runStatus, { status: row.runStatus, result_json: row.status === 'succeeded' ? '{}' : 'error text' });
    const { service, preview } = await f.selected(f.service(), statuses.map(row => row.runStatus));
    expect(JSON.stringify(preview)).not.toMatch(/SENSITIVE|TEST-TOKEN|error text/);
    for (const item of preview.items) await service.execute('wf', 'admin', {
      configId: input.configId, flowId: item.flowId, itemId: item.itemId, resend: true, reason: 'Reviewed terminal notification recovery' });
    expect(f.calls).toHaveLength(6);
    for (const [index, call] of f.calls.entries()) {
      const expected = statuses[index]; expect(call).toMatchObject({ url, redirect: 'error' });
      expect(call.headers).toMatchObject({ 'X-Callback-Config-Id': input.configId, 'X-Callback-Timestamp': String(NOW),
        'X-Callback-Signature-256': `sha256=${createHmac('sha256', 'TEST-TOKEN').update(`${NOW}.${call.rawBody}`).digest('hex')}` });
      expect(JSON.parse(call.rawBody)).toMatchObject({ flow_id: expected.runStatus, status: expected.status,
        ext_info: { flow_runs: { status: expected.runStatus, credentials_json: null },
          node_executions: [{ output_json: '{"output":"SENSITIVE-OUTPUT"}' }] } });
    }
    expect(f.raw.prepare('SELECT flow_id, notify_event, callback_url, request_body, request_headers, response_body FROM http_callback_logs ORDER BY id').all())
      .toEqual(statuses.map(row => ({ flow_id: row.runStatus, notify_event: row.notifyEvent,
        callback_url: 'https://cortex.example.test', request_body: null, request_headers: null, response_body: null })));
  });
  it.each(['running', 'waiting', 'blocked', 'queued', 'pending', 'timed_out', 'rejected', 'skipped', 'Succeeded', 'succeeded '])
    ('does not invent a callback for nonterminal/fanout-only %s', async runStatus => {
    run(runStatus); f.raw.exec("UPDATE http_callback_configs SET notify_on = '[]'");
    const { service, preview, input: execute } = await f.selected();
    expect(preview.items[0]).toMatchObject({ runStatus, status: 'ineligible' });
    expect(preview.items[0].reasons).toContain('NOT_TERMINAL'); expect(preview.items[0]).not.toHaveProperty('notifyEvent');
    await expect(service.execute('wf', 'admin', execute)).rejects.toMatchObject({ code: 'NOT_TERMINAL' });
    expect(f.calls).toHaveLength(0); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 0 });
  });
  it('omits optional status/event instead of emitting null for corrupt status', async () => {
    f.run('flow-1', { status: null, result_json: null });
    const preview = await f.service().preview('wf', 'admin', input);
    expect(preview.items[0].status).toBe('ineligible');
    expect(preview.items[0]).not.toHaveProperty('runStatus'); expect(preview.items[0]).not.toHaveProperty('notifyEvent');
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
  // Explicit IDs resend all terminal aliases despite same-event or cross-event logs;
  // the same logs still exclude runs from a time-range preview.
  it.each([
    { ...statuses[0], existing: 'workflow_succeeded' },
    { ...statuses[1], existing: 'workflow_failed' },
    { ...statuses[2], existing: 'workflow_failed' },
    { ...statuses[3], existing: 'workflow_cancelled' },
    { ...statuses[4], existing: 'workflow_succeeded' },
    { ...statuses[5], existing: 'workflow_cancelled' },
  ])
    ('explicit $runStatus resend ignores $existing regardless of config/URL/row status', async ({ runStatus, status, existing }) => {
    run(runStatus, status === 'succeeded' ? '{}' : null);
    f.raw.exec("UPDATE http_callback_configs SET notify_on = '[]'");
    f.log({ notify_event: existing, status: 'suppressed', config_id: 'deleted-config', node_id: 'old-node', callback_source: 'node-level' });
    const { service, preview, input: execute } = await f.selected();
    expect(preview.items[0]).toMatchObject({ status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    expect((await service.preview('wf', 'admin', range)).items).toEqual([]);
    expect(await service.execute('wf', 'admin', execute)).toMatchObject({ state: 'received' });
    expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT notify_event FROM http_callback_logs ORDER BY id').all())
      .toEqual([{ notify_event: existing }, { notify_event: statuses.find(row => row.runStatus === runStatus)!.notifyEvent }]);
  });
  it.each(events)('late %s after preview prevents HTTP and duplicate logging', async notifyEvent => {
    run('failed'); f.raw.exec("UPDATE http_callback_configs SET notify_on = '[]'");
    const { input: execute, service } = await f.selectedRange();
    f.log({ notify_event: notifyEvent, status: 'failed', config_id: 'deleted-config' });
    await expect(service.execute('wf', 'admin', execute)).rejects.toMatchObject({ code: 'CALLBACK_LOG_EXISTS' });
    expect(f.calls).toHaveLength(0); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 1 });
  });
});
