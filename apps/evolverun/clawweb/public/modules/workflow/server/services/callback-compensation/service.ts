import { randomUUID } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { CallbackCompensationSource } from '../../repositories/callback-compensation-source.js';
import type { RunSnapshot } from '../../repositories/callback-compensation-source.js';
import { CallbackCompensationRepository } from '../../repositories/callback-compensation-repository.js';
import { postAuthorityWithinBudget } from '../../repositories/callback-compensation-authority.js';
import type { BatchRow, ItemRow } from '../../repositories/callback-compensation-repository.js';
import type { HttpCallbackConfigRow } from '../../repositories/http-callback-config-repository.js';
import type { BatchDto, CallbackCompensationServiceApi, CapabilitiesDto, CompensationOptions,
  CreateInput, PreviewDto, PreviewInput, PreviewItemDto, TerminalNotifyEvent } from './types.js';
import { CompensationError } from './types.js';
import { hash } from './protection.js';
import { buildPayload, configHash, configReasons, receiverDto, redactedPayload, runReasons } from './policy.js';
import { terminalCallback } from './terminal.js';
import { callbackHeaders } from './transport.js';
import { repairAudit } from './audit.js';
export { CompensationError } from './types.js';
export type * from './types.js';

/**
 * The frozen record contains only identifiers and fingerprints. The callback
 * body is rebuilt from the authoritative run/config immediately before POST;
 * secrets and business payloads are never persisted by the compensation tables.
 */
interface FrozenItem {
  itemId: string; workflowId: string; flowId: string; environment: string; actorId: string;
  configId: string; configName: string; callbackOrigin: string; configHash: string; snapshotHash: string;
  includeNodeOutput: boolean; deliveryKey: string;
  metadataVersion?: 2; runStatus?: string; notifyEvent?: TerminalNotifyEvent;
}
interface PreviewFrozen { environment: string; workflowId: string; actorId: string; items: FrozenItem[] }
interface BatchMetadata { environment: string; workflowId: string; actorId: string; previewId: string; reason: string }
const TTL = 15 * 60_000;
function nonblank(value: unknown, max = 255): value is string {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= max;
}
function duplicate(error: unknown): boolean {
  const e = error as { code?: string; errno?: number };
  return e?.code === 'SQLITE_CONSTRAINT_UNIQUE' || e?.code === 'SQLITE_CONSTRAINT_PRIMARYKEY'
    || e?.code === 'ER_DUP_ENTRY' || e?.errno === 1062;
}
function iso(ms: number): string { return new Date(ms).toISOString(); }
function freeze(value: PreviewFrozen | FrozenItem): string { return JSON.stringify(value); }
function thaw<T>(value: string): T {
  try {
    if (value.startsWith('v1.')) throw new Error('Legacy protected snapshot');
    const parsed = JSON.parse(value) as T;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Invalid snapshot');
    return parsed;
  } catch { throw new CompensationError('FROZEN_SNAPSHOT_INVALID', 409); }
}

/** Only historical unversioned records lacking BOTH fields are success-only. New
 * versioned records must have a complete, valid pair; never infer it from live state.
 */
function frozenTerminal(f: FrozenItem): { runStatus: string; notifyEvent: TerminalNotifyEvent } {
  if ([f.itemId, f.workflowId, f.flowId, f.environment, f.actorId, f.configId, f.configHash, f.snapshotHash, f.deliveryKey]
    .some(value => !nonblank(value)) || typeof f.configName !== 'string' || typeof f.callbackOrigin !== 'string'
    || typeof f.includeNodeOutput !== 'boolean') throw new CompensationError('FROZEN_SNAPSHOT_INVALID', 409);
  if (!Object.hasOwn(f, 'metadataVersion') && !Object.hasOwn(f, 'runStatus') && !Object.hasOwn(f, 'notifyEvent'))
    return { runStatus: 'succeeded', notifyEvent: terminalCallback('succeeded')!.notifyEvent };
  const callback = terminalCallback(f.runStatus);
  if (f.metadataVersion !== 2 || typeof f.runStatus !== 'string' || !callback || callback.notifyEvent !== f.notifyEvent)
    throw new CompensationError('FROZEN_SNAPSHOT_INVALID', 409);
  return { runStatus: f.runStatus, notifyEvent: f.notifyEvent };
}

/** No Bot/ClawMind/status writers. Existing callback configuration owns signing. */
export class CallbackCompensationService implements CallbackCompensationServiceApi {
  private readonly repo: CallbackCompensationRepository;
  private readonly source: CallbackCompensationSource;
  private readonly now: () => number;
  private readonly environmentKey: string;
  private activeTick: Promise<void> | null = null;
  private closed = false;
  constructor(private readonly db: IDatabase, private readonly options: CompensationOptions) {
    if (!nonblank(options.environment, 128)) throw new CompensationError('ENVIRONMENT_REQUIRED', 400);
    this.now = options.now ?? Date.now;
    this.environmentKey = hash(options.environment);
    this.repo = new CallbackCompensationRepository(db);
    this.source = new CallbackCompensationSource(db);
  }
  private identity(workflowId: string, actorId: string): string {
    if (this.closed) throw new CompensationError('SERVICE_CLOSED', 503);
    if (this.db.dbType === 'noop') throw new CompensationError('DATABASE_UNAVAILABLE', 503);
    if (!nonblank(workflowId) || !nonblank(actorId)) throw new CompensationError('IDENTITY_REQUIRED', 403);
    return hash([this.options.environment, workflowId, actorId]);
  }
  async capabilities(workflowId: string): Promise<CapabilitiesDto> {
    this.identity(workflowId, 'capabilities');
    const configs = await this.source.configs(workflowId);
    return { workflowId, environment: this.options.environment, canPreview: true, executionEnabled: true,
      blockedReasons: [], configs: configs.filter(c => c.workflow_id === workflowId).map(receiverDto) };
  }
  private validateRange(input: PreviewInput): void {
    if (!input || !nonblank(input.configId)) throw new CompensationError('CONFIG_REQUIRED', 400);
    if (input.flowIds !== undefined) {
      if (!Array.isArray(input.flowIds) || input.flowIds.length < 1 || input.flowIds.length > 100
        || !input.flowIds.every(id => nonblank(id)) || new Set(input.flowIds).size !== input.flowIds.length)
        throw new CompensationError('INVALID_FLOW_SELECTION', 400);
      if (input.from !== undefined || input.to !== undefined) throw new CompensationError('AMBIGUOUS_RANGE', 400);
      return;
    }
    const valid = (v: unknown): v is string => typeof v === 'string'
      && /^\d{4}-\d\d-\d\dT.*(?:Z|[+-]\d\d:\d\d)$/.test(v) && Number.isFinite(Date.parse(v));
    if (!valid(input.from) || !valid(input.to) || Date.parse(input.from) > Date.parse(input.to)
      || Date.parse(input.to) - Date.parse(input.from) > 31 * 86_400_000)
      throw new CompensationError('INVALID_COMPLETION_RANGE', 400);
  }
  private async inspect(snapshot: RunSnapshot, config: HttpCallbackConfigRow): Promise<{
    status: PreviewItemDto['status']; reasons: string[];
  }> {
    const runErrors = runReasons(snapshot, this.options.environment, this.source.completedAt(snapshot));
    if (runErrors.includes('NOT_TERMINAL') || runErrors.includes('TRIAL_RUN'))
      return { status: 'ineligible', reasons: runErrors };
    const reasons = [...runErrors, ...configReasons(config, terminalCallback(snapshot.run.status)!.notifyEvent)];
    if (reasons.length) return { status: 'review', reasons };
    if (await this.source.hasTerminalCallbackLog(snapshot.run.workflow_id, snapshot.run.flow_id))
      return { status: 'delivered', reasons: ['CALLBACK_LOG_EXISTS'] };
    if (!postAuthorityWithinBudget(this.db, snapshot))
      return { status: 'review', reasons: ['AUTHORITY_SIZE_REQUIRES_REVIEW'] };
    return { status: 'eligible', reasons: ['NO_TERMINAL_CALLBACK_LOG'] };
  }
  private deliveryKey(workflowId: string, flowId: string, configId: string, itemId: string): string {
    // This is only an item ownership token. Callback delivery idempotency is
    // intentionally not inferred from it; http_callback_logs is the eligibility source.
    return hash([this.options.environment, workflowId, flowId, configId, itemId]);
  }
  async preview(workflowId: string, actorId: string, input: PreviewInput): Promise<PreviewDto> {
    const scope = this.identity(workflowId, actorId); this.validateRange(input);
    const config = await this.source.config(workflowId, input.configId);
    if (!config) throw new CompensationError('CONFIG_NOT_FOUND', 404);
    const flowIds = await this.source.candidates(workflowId, input);
    const previewId = randomUUID(); const frozen: PreviewFrozen = { environment: this.options.environment, workflowId, actorId, items: [] };
    const items: PreviewItemDto[] = [];
    for (const flowId of flowIds) {
      const snapshot = await this.source.snapshot(workflowId, flowId);
      if (!snapshot) throw new CompensationError('RUN_NOT_FOUND_IN_WORKFLOW', 404);
      const verdict = await this.inspect(snapshot, config);
      const itemId = randomUUID(); const callback = terminalCallback(snapshot.run.status);
      items.push({ itemId, flowId, ...(typeof snapshot.run.status === 'string' ? { runStatus: snapshot.run.status } : {}),
        ...(callback ? { notifyEvent: callback.notifyEvent } : {}), status: verdict.status, reasons: verdict.reasons,
        payload: redactedPayload(snapshot, config.include_node_output === 1) });
      if (verdict.status === 'eligible') {
        const callbackOrigin = receiverDto(config).targetOrigin;
        frozen.items.push({ metadataVersion: 2, runStatus: snapshot.run.status, notifyEvent: callback!.notifyEvent, itemId, workflowId, flowId, environment: this.options.environment, actorId,
          configId: config.config_id, configName: config.name, callbackOrigin, configHash: configHash(config),
          snapshotHash: snapshot.snapshotHash, includeNodeOutput: config.include_node_output === 1,
          deliveryKey: this.deliveryKey(workflowId, flowId, config.config_id, itemId) });
      }
    }
    const dto: PreviewDto = { previewId, workflowId, environment: this.options.environment, receiver: receiverDto(config),
      expiresAt: iso(this.now() + TTL), items, summary: { eligible: 0, delivered: 0, review: 0, ineligible: 0 } };
    for (const item of items) dto.summary[item.status]++;
    await this.repo.insertPreview({ preview_id: previewId, scope_key: scope, expires_ms: Date.parse(dto.expiresAt),
      dto_json: JSON.stringify(dto), frozen_cipher: freeze(frozen) });
    return dto;
  }
  private async checkFrozen(f: FrozenItem, source = this.source): Promise<{ config?: HttpCallbackConfigRow; snapshot?: RunSnapshot; reason?: string }> {
    const terminal = frozenTerminal(f);
    const snapshot = await source.snapshot(f.workflowId, f.flowId);
    if (!snapshot) return { reason: 'RUN_MISSING' };
    if (snapshot.run.status !== terminal.runStatus || snapshot.snapshotHash !== f.snapshotHash || runReasons(snapshot, this.options.environment, source.completedAt(snapshot)).length)
      return { reason: 'RUN_SNAPSHOT_DRIFT' };
    const config = await source.config(f.workflowId, f.configId);
    if (!config || configHash(config) !== f.configHash || configReasons(config, terminal.notifyEvent).length) return { reason: 'CONFIG_DRIFT' };
    if (await source.hasTerminalCallbackLog(f.workflowId, f.flowId)) return { reason: 'CALLBACK_LOG_EXISTS' };
    const latest = await source.snapshot(f.workflowId, f.flowId);
    if (!latest || latest.snapshotHash !== f.snapshotHash) return { reason: 'RUN_SNAPSHOT_DRIFT' };
    const latestConfig = await source.config(f.workflowId, f.configId);
    if (!latestConfig || configHash(latestConfig) !== f.configHash) return { reason: 'CONFIG_DRIFT' };
    if (f.environment !== this.options.environment || f.includeNodeOutput !== (latestConfig.include_node_output === 1)
      || f.callbackOrigin !== receiverDto(latestConfig).targetOrigin
      || this.deliveryKey(f.workflowId, f.flowId, f.configId, f.itemId) !== f.deliveryKey)
      return { reason: 'FROZEN_SNAPSHOT_INVALID' };
    if (!postAuthorityWithinBudget(this.db, latest)) return { reason: 'AUTHORITY_SIZE_REQUIRES_REVIEW' };
    return { config: latestConfig, snapshot: latest };
  }
  async create(workflowId: string, actorId: string, input: CreateInput): Promise<BatchDto> {
    const scope = this.identity(workflowId, actorId);
    if (!input || !nonblank(input.reason, 500) || input.reason.trim().length < 10) throw new CompensationError('REASON_REQUIRED_10_500', 400);
    if (typeof input.requestKey !== 'string' || input.requestKey.length < 8 || input.requestKey.length > 128)
      throw new CompensationError('INVALID_REQUEST_KEY', 400);
    if (!nonblank(input.previewId, 64) || !Array.isArray(input.itemIds) || input.itemIds.length < 1 || input.itemIds.length > 100
      || !input.itemIds.every(id => nonblank(id, 64)) || new Set(input.itemIds).size !== input.itemIds.length)
      throw new CompensationError('INVALID_ITEM_SELECTION', 400);
    const requestKey = hash([scope, input.requestKey]);
    const requestHash = hash({ previewId: input.previewId, itemIds: [...input.itemIds].sort(), reason: input.reason.trim() });
    const replay = async (): Promise<BatchDto | null> => {
      const old = await this.repo.request(requestKey);
      if (!old) return null;
      if (old.scope_key !== scope || old.request_hash !== requestHash) throw new CompensationError('REQUEST_KEY_CONFLICT', 409);
      return this.get(workflowId, actorId, old.batch_id);
    };
    const old = await replay(); if (old) return old;
    const preview = await this.repo.preview(input.previewId);
    if (!preview || preview.scope_key !== scope) throw new CompensationError('PREVIEW_NOT_FOUND', 404);
    if (Number(preview.expires_ms) <= this.now()) throw new CompensationError('PREVIEW_EXPIRED', 409);
    if (!preview.frozen_cipher) throw new CompensationError('SELECTION_NOT_ELIGIBLE', 409);
    const frozen = thaw<PreviewFrozen>(preview.frozen_cipher);
    if (frozen.environment !== this.options.environment || frozen.workflowId !== workflowId || frozen.actorId !== actorId)
      throw new CompensationError('PREVIEW_NOT_FOUND', 404);
    const selected = input.itemIds.map(id => frozen.items.find(i => i.itemId === id))
      .map(f => f ? { ...f, ...frozenTerminal(f), metadataVersion: 2 as const } : undefined);
    if (selected.some(i => !i)) throw new CompensationError('SELECTION_NOT_ELIGIBLE', 409);
    const batchId = randomUUID();
    try {
      await this.db.transaction(async tx => {
        const repo = new CallbackCompensationRepository(tx); const source = new CallbackCompensationSource(tx);
        for (const f of selected) {
          const checked = await this.checkFrozen(f!, source);
          if (checked.reason) throw new CompensationError(checked.reason, 409);
        }
        await repo.insertBatch({ batch_id: batchId, environment_key: this.environmentKey, scope_key: scope,
          request_key: requestKey, request_hash: requestHash, stopped: 0,
          metadata_json: JSON.stringify({ environment: this.options.environment, workflowId, actorId,
            previewId: input.previewId, reason: input.reason.trim() } satisfies BatchMetadata) });
        for (const f of selected) await repo.insertItem({ item_id: f!.itemId, batch_id: batchId,
          environment_key: this.environmentKey, delivery_key: f!.deliveryKey, flow_id: f!.flowId,
          frozen_cipher: freeze(f!) });
      });
    } catch (error) {
      // A competing request can win between the pre-read and transaction/unique insert.
      if (duplicate(error)) { const winner = await replay(); if (winner) return winner; }
      throw error;
    }
    return this.get(workflowId, actorId, batchId);
  }
  private async owned(workflowId: string, actorId: string, batchId: string): Promise<BatchRow> {
    const scope = this.identity(workflowId, actorId);
    const row = await this.repo.batch(batchId);
    if (!row || row.batch_id !== batchId || row.scope_key !== scope || row.environment_key !== this.environmentKey)
      throw new CompensationError('BATCH_NOT_FOUND', 404);
    const metadata: BatchMetadata = JSON.parse(row.metadata_json);
    if (metadata.workflowId !== workflowId || metadata.actorId !== actorId || metadata.environment !== this.options.environment)
      throw new CompensationError('BATCH_NOT_FOUND', 404);
    return row;
  }
  async get(workflowId: string, actorId: string, batchId: string): Promise<BatchDto> {
    const row = await this.owned(workflowId, actorId, batchId);
    const items = (await this.repo.items(batchId)).map(i => {
      let terminal = {};
      try { terminal = frozenTerminal(thaw<FrozenItem>(i.frozen_cipher)); }
      catch { /* Legacy ciphertext/invalid metadata remains visible without inferred fields. */ }
      return { ...terminal, itemId: i.item_id, flowId: i.flow_id, state: i.state,
      ...(i.reason ? { reason: i.reason } : {}), ...(i.http_status != null ? { httpStatus: i.http_status } : {}), auditPending: i.audit_pending === 1 };
    });
    const counts: Record<string, number> = { queued: 0, sending: 0, received: 0, failed: 0, unknown: 0, skipped: 0, auditPending: 0 };
    for (const item of items) { counts[item.state]++; if (item.auditPending) counts.auditPending++; }
    const status = row.stopped ? 'stopped' : counts.sending ? 'running' : counts.queued ? 'queued' : 'completed';
    return { batchId, workflowId, environment: this.options.environment, status, items, counts };
  }
  async stop(workflowId: string, actorId: string, batchId: string): Promise<BatchDto> {
    await this.owned(workflowId, actorId, batchId);
    await this.db.transaction(tx => new CallbackCompensationRepository(tx).stop(batchId));
    return this.get(workflowId, actorId, batchId);
  }
  tick(): Promise<void> {
    if (this.closed) return Promise.resolve();
    if (this.activeTick) return this.activeTick;
    this.activeTick = this.runTick().finally(() => { this.activeTick = null; });
    return this.activeTick;
  }
  private async runTick(): Promise<void> {
    if (this.db.dbType === 'noop') throw new CompensationError('DATABASE_UNAVAILABLE', 503);
    await this.repo.recover(this.environmentKey, this.now());
    const rows = await this.repo.work(this.environmentKey);
    const auditFailures: unknown[] = [];
    const auditItem = async (row: ItemRow, frozen: FrozenItem): Promise<void> => {
      try { await this.audit(row, frozen); }
      catch (error) { auditFailures.push(error); }
    };
    for (const row of rows) {
      if (this.closed) break;
      const batch = await this.repo.batch(row.batch_id);
      if (!batch || batch.environment_key !== this.environmentKey) throw new Error('Compensation batch ownership missing');
      let f: FrozenItem;
      try { f = thaw<FrozenItem>(row.frozen_cipher); frozenTerminal(f); }
      catch (error) {
        if (!(error instanceof CompensationError) || error.code !== 'FROZEN_SNAPSHOT_INVALID') throw error;
        if (row.state === 'queued' && row.audit_pending === 0) await this.repo.skipInvalidQueued(row.item_id);
        else {
          await this.repo.quarantineInvalidAudit(row.item_id);
          auditFailures.push(error);
        }
        continue;
      }
      if (hash([f.environment, f.workflowId, f.actorId]) !== batch.scope_key || f.environment !== this.options.environment
        || f.itemId !== row.item_id || f.flowId !== row.flow_id || f.deliveryKey !== row.delivery_key)
        throw new CompensationError('FROZEN_OWNERSHIP_INVALID', 409);
      if (row.audit_pending === 1) { await auditItem(row, f); continue; }
      const claimUntil = this.now() + 60_000;
      if (!await this.repo.claim(row.item_id, claimUntil)) continue;
      const checked = await this.checkFrozen(f);
      const timeoutMs = Math.min(30_000, Math.max(1, Number.isFinite(checked.config?.timeout_ms) ? checked.config!.timeout_ms : 5000));
      const checkedAt = this.now();
      const postUntil = Math.max(claimUntil + 1, checkedAt + timeoutMs + 30_000);
      const authorized = checkedAt < claimUntil && await this.repo.authorizePost(row.item_id, claimUntil, checkedAt, postUntil,
        checked.snapshot && checked.config && !checked.reason ? { snapshot: checked.snapshot, config: checked.config } : null);
      if (!authorized || this.now() >= claimUntil) {
        await this.repo.abandonBeforePost(row.item_id, claimUntil, this.now(), checked.reason);
        continue;
      }
      const config = checked.config!; const rawBody = JSON.stringify(buildPayload(checked.snapshot!, f.includeNodeOutput));
      const controller = new AbortController(); let timer: ReturnType<typeof setTimeout>;
      let status: number | null = null;
      try {
        const response = await Promise.race([
          this.options.transport({ url: config.url, rawBody,
            headers: callbackHeaders(config.config_id, config.secret, rawBody, this.now()),
            timeoutMs, redirect: 'error', signal: controller.signal }),
          new Promise<never>((_, reject) => { timer = setTimeout(() => { controller.abort(); reject(new Error('Timeout')); }, timeoutMs); }),
        ]);
        status = Number.isInteger(response.status) && response.status >= 100 && response.status <= 599 ? response.status : null;
      } catch { /* Sent or possibly sent: persist unknown, never capture transport errors. */ }
      finally { clearTimeout(timer!); }
      const received = status !== null && status >= 200 && status < 300;
      await this.repo.settle(row.item_id, received ? 'received' : 'unknown',
        received ? 'HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION' : 'HTTP_OUTCOME_UNKNOWN', status, true);
      await auditItem(row, f);
    }
    if (auditFailures.length === 1) throw auditFailures[0];
    if (auditFailures.length > 1) throw new AggregateError(auditFailures, 'Compensation audit repairs failed');
  }
  private async audit(row: ItemRow, f: FrozenItem): Promise<void> {
    await repairAudit(this.db, row.item_id, { workflowId: f.workflowId, flowId: f.flowId,
      configId: f.configId, configName: f.configName, url: f.callbackOrigin, notifyEvent: frozenTerminal(f).notifyEvent });
  }
  async close(): Promise<void> {
    this.closed = true;
    await this.activeTick;
  }
  shutdown(): Promise<void> { return this.close(); }
}
