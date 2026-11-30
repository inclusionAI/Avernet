import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fixture, type Fixture, NOW, range } from './fixture.js';
import { CallbackCompensationSource } from '../../../repositories/callback-compensation-source.js';
let f: Fixture;
beforeEach(() => { f = fixture(); f.run(); f.config(); });
afterEach(async () => { vi.restoreAllMocks(); await f.close(); });
const input = { configId: 'callback-string-id', flowIds: ['flow-1'] };

describe('callback-log based compensation eligibility', () => {
  it('previews and executes without an evidence provider or extra key, keeping the preview redacted', async () => {
    const s = f.service();
    expect(await s.capabilities('wf')).toMatchObject({ canPreview: true, executionEnabled: true, blockedReasons: [] });
    const p = await s.preview('wf', 'admin', input);
    expect(p.items[0]).toMatchObject({ status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    const text = JSON.stringify(p); expect(text).not.toMatch(/SENSITIVE|TEST-TOKEN|fake|secret_param/);
    expect(text).not.toContain('https://cortex.example.test/exact');
    const result = await s.execute('wf', 'admin', { configId: input.configId, flowId: 'flow-1', itemId: p.items[0].itemId,
      resend: true, reason: 'Reviewed notification recovery' });
    expect(f.calls).toHaveLength(1);
    expect(result).toMatchObject({ state: 'received', auditPending: false });
    await s.tick(); expect(f.calls).toHaveLength(1);
  });
  it.each(['running', 'waiting', 'blocked', 'queued', 'pending', 'timed_out', 'rejected', 'Succeeded', 'succeeded '])('rejects unsupported/nonterminal status %j', async status => {
    f.raw.prepare('UPDATE flow_runs SET status=?').run(status);
    expect((await f.service().preview('wf', 'admin', input)).items[0].status).toBe('ineligible');
  });
  it('excludes trial based on server-owned release relation, not a caller checkbox', async () => {
    f.raw.exec("INSERT INTO workflow_repair_release_records VALUES ('flow-1','trial_run')");
    expect((await f.service().preview('wf', 'admin', input)).items[0]).toMatchObject({ status: 'ineligible', reasons: ['TRIAL_RUN'] });
  });
  it.each([null, 'prod', 'test', 'custom', 'prepub'])('treats run label %j as neither deployment provenance nor authorization proof', async env => {
    f.raw.prepare('UPDATE flow_runs SET env=?').run(env);
    const preview = await f.service().preview('wf', 'admin', input);
    expect(preview.environment).toBe('pre');
    expect(preview.items[0]).toMatchObject({ status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    expect(f.calls).toHaveLength(0);
  });
  it.each(['delivered', 'failed', 'sent', 'skipped', 'suppressed', 'unknown', 'pending', '', 'DELIVERED'])
    ('explicit resend ignores terminal log status %j; time selection still excludes it', async status => {
    f.log({ status, config_id: 'unrelated-config', callback_url: 'https://different.example.test/callback' });
    const p = await f.service().preview('wf', 'admin', input);
    expect(p.items[0]).toMatchObject({ status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    expect(p.summary).toEqual({ eligible: 1, delivered: 0, review: 0, ineligible: 0 });
    expect((await f.service().preview('wf', 'admin', range)).items).toEqual([]);
    expect(f.calls).toHaveLength(0);
  });
  it('uses a bounded existence query with only workflow, flow and terminal event predicates', async () => {
    for (let i = 0; i < 120; i++) f.log({ notify_event: 'workflow_started' });
    f.log({ status: 'unknown', config_id: 'deleted-config', callback_url: 'https://different.example.test' });
    const query = vi.spyOn(f.db, 'query');
    expect(await new CallbackCompensationSource(f.db).hasTerminalCallbackLog('wf', 'flow-1')).toBe(true);
    const logQueries = query.mock.calls.filter(([sql]) => sql.includes('FROM http_callback_logs'));
    expect(logQueries).toHaveLength(1);
    const [sql, params] = logQueries[0];
    expect(sql).toMatch(/SELECT 1 AS found FROM http_callback_logs/);
    expect(sql).toMatch(/WHERE workflow_id = \? AND flow_id = \? AND notify_event IN \('workflow_succeeded', 'workflow_failed', 'workflow_cancelled'\) LIMIT 1/);
    expect(sql).not.toMatch(/config_id|callback_url|status/);
    expect(params).toEqual(['wf', 'flow-1']);
  });
  it.each([
    { workflow_id: 'other-workflow' }, { flow_id: 'other-flow' }, { notify_event: 'workflow_started' },
    { notify_event: 'node_succeeded' },
  ])('does not let a different workflow, flow or event suppress compensation: %j', async change => {
    f.log(change);
    expect((await f.service().preview('wf', 'admin', range)).items[0])
      .toMatchObject({ status: 'eligible', reasons: ['NO_TERMINAL_CALLBACK_LOG'] });
  });
  it('explicit resend still rejects node ownership mismatch even with existing terminal logs', async () => {
    f.log(); f.raw.exec("UPDATE node_executions SET workflow_id='other'");
    const { preview, input: execute, service } = await f.selected();
    expect(preview.items[0]).toMatchObject({ status: 'review', reasons: ['NODE_OWNERSHIP_MISMATCH'] });
    await expect(service.execute('wf', 'admin', execute)).rejects.toMatchObject({ code: 'NODE_OWNERSHIP_MISMATCH' });
    expect(f.calls).toHaveLength(0); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 1 });
  });
  it.each(['result_json', 'params_json', 'input_json'])('corrupt %s requires review', async field => {
    f.raw.exec(`UPDATE flow_runs SET ${field} = 'INVALID JSON'`);
    expect((await f.service().preview('wf', 'admin', input)).items[0].reasons).toContain('INVALID_RUN_JSON');
  });
  it('database read failure is not treated as a missing callback log', async () => {
    f.raw.exec('DROP TABLE http_callback_logs');
    await expect(f.service().preview('wf', 'admin', range)).rejects.toThrow(/no such table/);
    expect(f.calls).toHaveLength(0);
  });
  it('enforces completion-time and explicit selection bounds, without a range-wide count', async () => {
    const s = f.service();
    await expect(s.preview('wf', 'admin', { configId: 'callback-string-id', from: '2026-10-01T00:00:00Z', to: '2026-11-28T00:00:00Z' }))
      .rejects.toMatchObject({ code: 'INVALID_COMPLETION_RANGE' });
    await expect(s.preview('wf', 'admin', { ...input, flowIds: Array.from({ length: 101 }, (_, i) => `run-${i}`) }))
      .rejects.toMatchObject({ code: 'INVALID_FLOW_SELECTION' });
    for (let i = 0; i < 100; i++) f.run(`another-${i}`);
    const page = await s.preview('wf', 'admin', { configId: 'callback-string-id', from: new Date(NOW - 86_400_000).toISOString(), to: new Date(NOW).toISOString() });
    expect(page.items).toHaveLength(20); expect(page.nextCursor).toBeTypeOf('string');
  });
});
