import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fixture, type Fixture, NOW, range } from './fixture.js';
import { CallbackCompensationService } from '../service.js';
import { CallbackCompensationSource } from '../../../repositories/callback-compensation-source.js';
import { configHash } from '../policy.js';
import { hash } from '../protection.js';
import { callbackHeaders } from '../transport.js';
import type { CompensationTransportRequest } from '../types.js';
let f: Fixture;
beforeEach(() => { f = fixture(); f.run(); f.config(); });
afterEach(async () => { vi.restoreAllMocks(); await f.close(); });
const flush = () => new Promise<void>(resolve => setImmediate(resolve));

/** Gate a completed read so concurrent changes must be caught by the last read-only checkpoint. */
function pauseRead(needle = 'SELECT 1 AS found FROM http_callback_logs') {
  const actual = f.db.query.bind(f.db); let release!: () => void, arrived!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const entered = new Promise<void>(resolve => { arrived = resolve; });
  let paused = false;
  vi.spyOn(f.db, 'query').mockImplementation(async <T>(sql: string, params?: unknown[]): Promise<T[]> => {
    const rows = await actual<T>(sql, params);
    if (!paused && sql.includes(needle)) { paused = true; arrived(); await gate; }
    return rows;
  });
  return { entered, release };
}

describe('stateless synchronous single-attempt execution', () => {
  it('uses deterministic content fingerprints; preview/capabilities/tick never write or send', async () => {
    const s = f.service(), writes = vi.spyOn(f.db, 'exec'), transactions = vi.spyOn(f.db, 'transaction');
    const a = await s.preview('wf', 'admin', range);
    const b = await s.preview('wf', 'another-admin', range);
    const source = new CallbackCompensationSource(f.db), snapshot = (await source.snapshot('wf', 'flow-1'))!;
    const config = (await source.config('wf', 'callback-string-id'))!;
    expect(a.items[0].itemId).toBe(hash(['wf', 'flow-1', snapshot.snapshotHash, configHash(config)]));
    expect(a.items[0].itemId).toBe(b.items[0].itemId); expect(a.previewId).not.toBe(b.previewId);
    await s.capabilities('wf'); await s.tick();
    expect(writes).not.toHaveBeenCalled(); expect(transactions).not.toHaveBeenCalled(); expect(f.calls).toHaveLength(0);
    expect(f.raw.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%compensation%'").all()).toEqual([]);
    expect(s).not.toHaveProperty('create'); expect(s).not.toHaveProperty('get'); expect(s).not.toHaveProperty('stop');
  });
  it.each([undefined, false])('resend=%s stays missing-log only, with one audit after HTTP and no reservation', async resend => {
    const { input, service } = await f.selectedRange();
    const execute = { ...input, ...(resend === undefined ? {} : { resend }) };
    const writes = vi.spyOn(f.db, 'exec'), transactions = vi.spyOn(f.db, 'transaction');
    const value = await service.execute('wf', 'admin', execute);
    expect(value).toMatchObject({ ...{ itemId: input.itemId, flowId: input.flowId }, state: 'received', auditPending: false });
    expect(writes).toHaveBeenCalledTimes(1); expect(writes.mock.calls[0][0]).toMatch(/^INSERT INTO http_callback_logs/);
    expect(transactions).not.toHaveBeenCalled(); expect(f.calls).toHaveLength(1);
    await expect(service.execute('wf', 'admin', execute)).rejects.toMatchObject({ code: 'CALLBACK_LOG_EXISTS' });
    await service.tick(); expect(f.calls).toHaveLength(1);
    expect(JSON.stringify(f.raw.prepare('SELECT * FROM http_callback_logs').all())).not.toMatch(/SENSITIVE|TEST-TOKEN/);
  });
  it('appends every explicit resend to old logs, including repeated use of an unchanged preview', async () => {
    f.log({ status: 'unknown', notify_event: 'workflow_failed' });
    const old = f.raw.prepare('SELECT * FROM http_callback_logs').get();
    const { input, service, preview } = await f.selected();
    const writes = vi.spyOn(f.db, 'exec'), reads = vi.spyOn(f.db, 'query');
    expect(preview.items[0]).toMatchObject({ status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    for (const httpStatus of [200, 204]) {
      f.outcome(httpStatus);
      expect(await service.execute('wf', 'admin', input)).toMatchObject({ state: 'received', httpStatus, auditPending: false });
    }
    expect(f.calls).toHaveLength(2); expect(writes).toHaveBeenCalledTimes(2);
    expect(writes.mock.calls.every(([sql]) => sql.startsWith('INSERT INTO http_callback_logs') && !/IGNORE|UPSERT|CONFLICT|UPDATE/i.test(sql))).toBe(true);
    expect(reads.mock.calls.some(([sql]) => sql.includes('FROM http_callback_logs'))).toBe(false);
    expect(f.raw.prepare('SELECT * FROM http_callback_logs ORDER BY id').all()[0]).toEqual(old);
    expect(f.raw.prepare('SELECT response_status_code, error_message, attempt, max_attempts FROM http_callback_logs ORDER BY id LIMIT -1 OFFSET 1').all())
      .toEqual([200, 204].map(response_status_code => ({ response_status_code, error_message: null, attempt: 1, max_attempts: 1 })));
    const fresh = await service.preview('wf', 'admin', { configId: input.configId, flowIds: [input.flowId] });
    expect(fresh.items[0]).toMatchObject({ itemId: input.itemId, status: 'eligible', reasons: ['EXPLICIT_RUN_RESEND'] });
    expect((await service.preview('wf', 'admin', range)).items).toEqual([]);
    await service.tick(); expect(f.calls).toHaveLength(2);
  });
  it('binds the selection mode into the fingerprint, rejecting upgrades and missing/false resend flags', async () => {
    const { input: ordinary, service } = await f.selectedRange();
    const { input: explicit } = await f.selected(service);
    const source = new CallbackCompensationSource(f.db), snapshot = (await source.snapshot('wf', 'flow-1'))!;
    const config = (await source.config('wf', 'callback-string-id'))!;
    expect(explicit.itemId).toBe(hash(['wf', 'flow-1', snapshot.snapshotHash, configHash(config), 'explicit-run-resend']));
    expect(explicit.itemId).not.toBe(ordinary.itemId);
    // Reject the policy mismatch even before any callback history exists.
    await expect(service.execute('wf', 'admin', { ...ordinary, resend: true })).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    f.log();
    for (const resend of [undefined, false])
      await expect(service.execute('wf', 'admin', { ...explicit, resend })).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    await expect(service.execute('wf', 'admin', { ...ordinary, resend: true })).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    expect(f.calls).toHaveLength(0); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 1 });
  });
  it.each([null, 0, 1, 'true', 'false', [], {}].map(resend => [resend]))('rejects non-boolean resend=%j before reads, sends or writes', async resend => {
    const { input, service } = await f.selected();
    const reads = vi.spyOn(f.db, 'query'), writes = vi.spyOn(f.db, 'exec');
    await expect(service.execute('wf', 'admin', { ...input, resend: resend as never }))
      .rejects.toMatchObject({ code: 'INVALID_INPUT', status: 400 });
    expect(reads).not.toHaveBeenCalled(); expect(writes).not.toHaveBeenCalled(); expect(f.calls).toHaveLength(0);
  });
  it.each([
    "UPDATE flow_runs SET status='running'", 'UPDATE flow_runs SET retry_epoch=1',
    "UPDATE flow_runs SET result_json='\"changed\"'", "UPDATE flow_runs SET env='custom'",
    "UPDATE flow_runs SET current_phase='P7'", "UPDATE node_executions SET input_json='\"changed\"'",
    "UPDATE node_executions SET output_json='\"changed\"'", 'DELETE FROM node_executions',
    "UPDATE http_callback_configs SET secret='rotated'", 'UPDATE http_callback_configs SET enabled=0',
    'UPDATE http_callback_configs SET timeout_ms=9000', "UPDATE http_callback_configs SET url='https://other.example.test'",
    'UPDATE http_callback_configs SET include_node_output=1',
    "INSERT INTO workflow_repair_release_records VALUES ('flow-1','trial_run')",
  ])('fresh fingerprint rejects drift: %s', async sql => {
    const { input, service } = await f.selected(); f.raw.exec(sql);
    await expect(service.execute('wf', 'admin', input)).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    expect(f.calls).toHaveLength(0); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 0 });
  });
  it.each([
    "UPDATE flow_runs SET status='running'", 'UPDATE flow_runs SET retry_epoch=1',
    "UPDATE node_executions SET output_json='\"changed\"'", "UPDATE node_executions SET workflow_id='other'",
    "UPDATE http_callback_configs SET secret='rotated'", 'DELETE FROM flow_runs',
    "INSERT INTO workflow_repair_release_records VALUES ('flow-1','trial_run')",
  ])('explicit resend retains the last read-only checkpoint against concurrent drift: %s', async sql => {
    const { input, service } = await f.selected(); const gate = pauseRead('SELECT record_id FROM workflow_repair_release_records');
    const result = service.execute('wf', 'admin', input); const rejection = expect(result).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    await gate.entered; f.raw.exec(sql); gate.release(); await rejection;
    expect(f.calls).toHaveLength(0);
  });
  it.each([
    { notifyEvent: 'workflow_succeeded', resend: false }, { notifyEvent: 'workflow_failed', resend: false },
    { notifyEvent: 'workflow_cancelled', resend: false }, { notifyEvent: 'workflow_failed', resend: true },
  ])('final log race: $notifyEvent, explicit resend=$resend', async ({ notifyEvent, resend }) => {
    const { input, service } = resend ? await f.selected() : await f.selectedRange();
    const gate = pauseRead(resend ? 'SELECT record_id FROM workflow_repair_release_records' : undefined);
    const result = service.execute('wf', 'admin', input);
    const outcome = resend ? expect(result).resolves.toMatchObject({ state: 'received' })
      : expect(result).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    await gate.entered; f.log({ notify_event: notifyEvent, status: 'unknown', config_id: 'other' }); gate.release(); await outcome;
    expect(f.calls).toHaveLength(resend ? 1 : 0);
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: resend ? 2 : 1 });
  });
  it.each([
    ['omitted', {}], ['empty', { reason: '' }], ['whitespace', { reason: ' \t\n'.repeat(200) }],
    ['short', { reason: 'ok' }], ['500 trimmed UTF-16 units', { reason: ` \t${'😀'.repeat(250)}\n ` }],
  ])('accepts an optional reason: %s', async (_label, reasonInput) => {
    const { input, service } = await f.selected();
    const { configId, flowId, itemId, resend } = input;
    await expect(service.execute('wf', 'admin', { configId, flowId, itemId, resend, ...reasonInput }))
      .resolves.toMatchObject({ state: 'received', auditPending: false });
    expect(f.calls).toHaveLength(1);
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 1 });
  });
  it.each([null, 1, false, [], {}].map(reason => [reason]))('rejects a provided non-string reason (%j) before sending or writing', async reason => {
    const { input, service } = await f.selected();
    const writes = vi.spyOn(f.db, 'exec');
    await expect(service.execute('wf', 'admin', { ...input, reason: reason as never }))
      .rejects.toMatchObject({ code: 'INVALID_INPUT', status: 400 });
    expect(f.calls).toHaveLength(0); expect(writes).not.toHaveBeenCalled();
  });
  it.each(['x'.repeat(501), ` \t${'😀'.repeat(250)}x\n `])('rejects more than 500 trimmed UTF-16 units before sending or writing', async reason => {
    const { input, service } = await f.selected();
    const writes = vi.spyOn(f.db, 'exec');
    await expect(service.execute('wf', 'admin', { ...input, reason }))
      .rejects.toMatchObject({ code: 'REASON_TOO_LONG', status: 400 });
    expect(f.calls).toHaveLength(0); expect(writes).not.toHaveBeenCalled();
  });
  it('rejects unknown/cross-workflow/config/run/fingerprint and missing actor', async () => {
    const { input, service } = await f.selected();
    await expect(service.execute('other', 'admin', input)).rejects.toMatchObject({ code: 'CONFIG_NOT_FOUND' });
    await expect(service.execute('wf', '', input)).rejects.toMatchObject({ code: 'IDENTITY_REQUIRED' });
    await expect(service.execute('wf', 'admin', { ...input, flowId: 'missing' })).rejects.toMatchObject({ code: 'RUN_NOT_FOUND_IN_WORKFLOW' });
    await expect(service.execute('wf', 'admin', { ...input, itemId: '0'.repeat(64) })).rejects.toMatchObject({ code: 'ITEM_SNAPSHOT_DRIFT' });
    await expect(service.execute('wf', 'admin', { ...input, itemId: 'invalid' })).rejects.toMatchObject({ code: 'INVALID_ITEM_SELECTION' });
    expect(f.calls).toHaveLength(0);
  });
  it('noop database and missing deployment fail closed', async () => {
    expect(() => f.service({ environment: '' })).toThrow('ENVIRONMENT_REQUIRED');
    const s = new CallbackCompensationService({ ...f.db, dbType: 'noop' } as never, { environment: 'pre', transport: vi.fn() });
    await expect(s.capabilities('wf')).rejects.toMatchObject({ code: 'DATABASE_UNAVAILABLE' }); await s.close();
  });
  it('read errors are never an empty history, and last-checkpoint DB failure never posts', async () => {
    const { input, service } = await f.selectedRange();
    const actual = f.db.query.bind(f.db);
    vi.spyOn(f.db, 'query').mockImplementation(async (sql, params) => {
      if (sql.startsWith('SELECT 1 AS found WHERE')) throw new Error('read permission failure');
      return actual(sql, params);
    });
    await expect(service.execute('wf', 'admin', input)).rejects.toThrow('read permission failure'); expect(f.calls).toHaveLength(0);
    vi.restoreAllMocks(); f.raw.exec('DROP TABLE http_callback_logs');
    await expect(service.execute('wf', 'admin', input)).rejects.toThrow(/no such table/); expect(f.calls).toHaveLength(0);
  });
  it.each([301, 400, 408, 429, 500, 503, 0, 600, NaN])('HTTP %s is unknown, logged once and never retried', async status => {
    f.outcome(status); const { input, service } = await f.selected();
    expect(await service.execute('wf', 'admin', input)).toMatchObject({ state: 'unknown', auditPending: false });
    await service.tick(); await f.service().tick();
    expect(f.calls).toHaveLength(1); expect(f.raw.prepare('SELECT status, attempt, max_attempts FROM http_callback_logs').all())
      .toEqual([{ status: 'unknown', attempt: 1, max_attempts: 1 }]);
  });
  it('network rejection and transport exception content never leak and are not retried', async () => {
    const transport = vi.fn(async () => { throw new Error('SENSITIVE transport credentials'); });
    const { input, service } = await f.selected(f.service({ transport }));
    const result = await service.execute('wf', 'admin', input);
    expect(result).toMatchObject({ state: 'unknown', reason: 'HTTP_OUTCOME_UNKNOWN', auditPending: false });
    expect(JSON.stringify(result)).not.toContain('SENSITIVE'); expect(result).not.toHaveProperty('httpStatus');
    await service.tick(); expect(transport).toHaveBeenCalledTimes(1);
  });
  it('timeout aborts one attempt, commits unknown and does not retry', async () => {
    f.raw.exec('UPDATE http_callback_configs SET timeout_ms=5'); let signal!: AbortSignal;
    const transport = vi.fn(async (request: CompensationTransportRequest) => { signal = request.signal; return new Promise<{ status: number }>(() => {}); });
    const { input, service } = await f.selected(f.service({ transport }));
    expect(await service.execute('wf', 'admin', input)).toMatchObject({ state: 'unknown', auditPending: false });
    expect(signal.aborted).toBe(true); await service.tick(); expect(transport).toHaveBeenCalledTimes(1);
  });
  it.each([204, 503])('audit INSERT failure after HTTP %s is a distinct error with unknown/auditPending, never fake success or automatic repair', async status => {
    f.outcome(status); const { input, service } = await f.selected();
    f.raw.exec("CREATE TRIGGER fail_audit BEFORE INSERT ON http_callback_logs BEGIN SELECT RAISE(ABORT, 'SENSITIVE database details'); END");
    const error = await service.execute('wf', 'admin', input).catch(e => e);
    expect(error).toMatchObject({ code: 'COMPENSATION_AUDIT_FAILED', status: 503, item: {
      itemId: input.itemId, flowId: input.flowId, state: 'unknown', httpStatus: status, auditPending: true } });
    expect(String(error)).not.toContain('SENSITIVE'); expect(f.calls).toHaveLength(1);
    f.raw.exec('DROP TRIGGER fail_audit'); await service.tick(); await f.service().tick();
    expect(f.calls).toHaveLength(1); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 0 });
  });
  it('unconfirmed audit affectedRows is not success', async () => {
    const { input, service } = await f.selected(); vi.spyOn(f.db, 'exec').mockResolvedValueOnce({ affectedRows: 0 });
    await expect(service.execute('wf', 'admin', input)).rejects.toMatchObject({ code: 'COMPENSATION_AUDIT_FAILED', item: { state: 'unknown', auditPending: true } });
    expect(f.calls).toHaveLength(1);
  });
  it('close/shutdown waits for active HTTP and its audit, rejects new work, and tick stays a no-op', async () => {
    let release!: (value: { status: number }) => void; let entered!: () => void;
    const ready = new Promise<void>(resolve => { entered = resolve; });
    const transport = vi.fn(async () => { entered(); return new Promise<{ status: number }>(resolve => { release = resolve; }); });
    const { input, service } = await f.selected(f.service({ transport }));
    const executing = service.execute('wf', 'admin', input); await ready;
    let closed = false; const closing = service.shutdown().then(() => { closed = true; });
    await flush(); expect(closed).toBe(false); expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 0 });
    await expect(service.execute('wf', 'admin', input)).rejects.toMatchObject({ code: 'SERVICE_CLOSED' });
    release({ status: 204 }); expect(await executing).toMatchObject({ state: 'received', auditPending: false }); await closing;
    expect(f.raw.prepare('SELECT COUNT(*) n FROM http_callback_logs').get()).toEqual({ n: 1 }); await service.tick(); expect(transport).toHaveBeenCalledTimes(1);
  });
  it('close while waiting on a read prevents a late POST', async () => {
    const { input, service } = await f.selectedRange(); const gate = pauseRead();
    const executing = service.execute('wf', 'admin', input); const rejected = expect(executing).rejects.toMatchObject({ code: 'SERVICE_CLOSED' });
    await gate.entered; const closing = service.close(); gate.release(); await rejected; await closing; expect(f.calls).toHaveLength(0);
  });
  it('rebuilds exact persisted payload and lineage, excludes credentials/output, caps timeout', async () => {
    f.raw.exec("UPDATE flow_runs SET parent_flow_id='parent',root_flow_id='root'; UPDATE http_callback_configs SET timeout_ms=90000");
    const { input, service } = await f.selected(); await service.execute('wf', 'admin', input);
    const call = f.calls[0], body = JSON.parse(call.rawBody);
    expect(body).toMatchObject({ workflow_id: 'wf', flow_id: 'flow-1', status: 'succeeded', ext_info: { flow_runs: {
      parent_flow_id: 'parent', root_flow_id: 'root', current_phase: null, credentials_json: null,
      result_json: '{"result":"SENSITIVE-RESULT"}', params_json: '{"secret_param":"SENSITIVE-PARAM"}' } } });
    expect(body.ext_info.node_executions[0]).not.toHaveProperty('output_json'); expect(call.rawBody).not.toContain('fake');
    expect(call.timeoutMs).toBe(30000); expect(call.redirect).toBe('error');
    expect(callbackHeaders('string-id', '', '{}', NOW)).toEqual({ 'Content-Type': 'application/json', 'X-Callback-Config-Id': 'string-id' });
  });
});
