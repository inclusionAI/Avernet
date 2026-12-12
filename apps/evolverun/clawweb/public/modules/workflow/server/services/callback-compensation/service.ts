import { randomUUID } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { CallbackCompensationSource, type RunSnapshot } from '../../repositories/callback-compensation-source.js';
import { CallbackCompensationRepository } from '../../repositories/callback-compensation-repository.js';
import { postAuthorityWithinBudget } from '../../repositories/callback-compensation-authority.js';
import type { HttpCallbackConfigRow } from '../../repositories/http-callback-config-repository.js';
import type { BatchItemDto, CallbackCompensationServiceApi, CapabilitiesDto, CompensationOptions,
  ExecuteInput, PreviewDto, PreviewInput, PreviewItemDto } from './types.js';
import { CompensationAuditError, CompensationError } from './types.js';
import { hash } from './protection.js';
import { buildPayload, configHash, configReasons, receiverDto, redactedPayload, runReasons } from './policy.js';
import { terminalCallback } from './terminal.js';
import { callbackHeaders } from './transport.js';
export { CompensationAuditError, CompensationError } from './types.js';
export type * from './types.js';

function nonblank(value: unknown, max = 255): value is string {
  return typeof value === 'string' && value.trim().length > 0 && value.length <= max;
}
function fingerprint(snapshot: RunSnapshot, config: HttpCallbackConfigRow, resend = false): string {
  return hash([snapshot.run.workflow_id, snapshot.run.flow_id, snapshot.snapshotHash, configHash(config),
    ...(resend ? ['explicit-run-resend'] : [])]);
}

/** Browser owns selection/progress. Server reads authoritative data, makes one
 * synchronous attempt, then appends its outcome to the existing callback log.
 * No Bot/ClawMind/status writers, saved previews, batch records, or retry worker.
 */
export class CallbackCompensationService implements CallbackCompensationServiceApi {
  private readonly repo: CallbackCompensationRepository;
  private readonly source: CallbackCompensationSource;
  private readonly now: () => number;
  private readonly active = new Set<Promise<BatchItemDto>>();
  private closed = false;
  constructor(private readonly db: IDatabase, private readonly options: CompensationOptions) {
    if (!nonblank(options.environment, 128)) throw new CompensationError('ENVIRONMENT_REQUIRED', 400);
    this.now = options.now ?? Date.now;
    this.repo = new CallbackCompensationRepository(db);
    this.source = new CallbackCompensationSource(db);
  }
  private identity(workflowId: string, actorId: string): void {
    if (this.closed) throw new CompensationError('SERVICE_CLOSED', 503);
    if (this.db.dbType === 'noop') throw new CompensationError('DATABASE_UNAVAILABLE', 503);
    if (!nonblank(workflowId) || !nonblank(actorId)) throw new CompensationError('IDENTITY_REQUIRED', 403);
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
      if (input.from !== undefined || input.to !== undefined || input.limit !== undefined || input.cursor !== undefined) throw new CompensationError('AMBIGUOUS_RANGE', 400);
      return;
    }
    const valid = (v: unknown): v is string => typeof v === 'string'
      && /^\d{4}-\d\d-\d\dT.*(?:Z|[+-]\d\d:\d\d)$/.test(v) && Number.isFinite(Date.parse(v));
    if (!valid(input.from) || !valid(input.to) || Date.parse(input.from) > Date.parse(input.to)
      || Date.parse(input.to) - Date.parse(input.from) > 31 * 86_400_000)
      throw new CompensationError('INVALID_COMPLETION_RANGE', 400);
  }
  private async inspect(snapshot: RunSnapshot, config: HttpCallbackConfigRow, resend: boolean): Promise<{
    status: PreviewItemDto['status']; reasons: string[];
  }> {
    const runErrors = runReasons(snapshot, this.options.environment, this.source.completedAt(snapshot));
    if (runErrors.includes('NOT_TERMINAL') || runErrors.includes('TRIAL_RUN'))
      return { status: 'ineligible', reasons: runErrors };
    const reasons = [...runErrors, ...configReasons(config)];
    if (reasons.length) return { status: 'review', reasons };
    if (!resend && await this.source.hasTerminalCallbackLog(snapshot.run.workflow_id, snapshot.run.flow_id))
      return { status: 'delivered', reasons: ['CALLBACK_LOG_EXISTS'] };
    if (!postAuthorityWithinBudget(this.db, snapshot))
      return { status: 'review', reasons: ['AUTHORITY_SIZE_REQUIRES_REVIEW'] };
    return { status: 'eligible', reasons: [resend ? 'EXPLICIT_RUN_RESEND' : 'NO_TERMINAL_CALLBACK_LOG'] };
  }
  async preview(workflowId: string, actorId: string, input: PreviewInput): Promise<PreviewDto> {
    this.identity(workflowId, actorId); this.validateRange(input);
    const config = await this.source.config(workflowId, input.configId);
    if (!config) throw new CompensationError('CONFIG_NOT_FOUND', 404);
    const resend = input.flowIds !== undefined;
    const page = await this.source.candidates(workflowId, input);
    const items: PreviewItemDto[] = [];
    for (const flowId of page.flowIds) {
      const snapshot = await this.source.snapshot(workflowId, flowId);
      if (!snapshot) throw new CompensationError('RUN_NOT_FOUND_IN_WORKFLOW', 404);
      const verdict = await this.inspect(snapshot, config, resend);
      const callback = terminalCallback(snapshot.run.status);
      items.push({ itemId: fingerprint(snapshot, config, resend), flowId,
        ...(typeof snapshot.run.status === 'string' ? { runStatus: snapshot.run.status } : {}),
        ...(callback ? { notifyEvent: callback.notifyEvent } : {}), status: verdict.status, reasons: verdict.reasons,
        payload: redactedPayload(snapshot, config.include_node_output === 1) });
    }
    // Existing wire shape only: neither previewId nor expiresAt is persisted or execution authority.
    const dto: PreviewDto = { previewId: randomUUID(), workflowId, environment: this.options.environment, receiver: receiverDto(config),
      expiresAt: new Date(this.now() + 15 * 60_000).toISOString(), items,
      summary: { eligible: 0, delivered: 0, review: 0, ineligible: 0 },
      ...(page.nextCursor ? { nextCursor: page.nextCursor } : {}) };
    for (const item of items) dto.summary[item.status]++;
    return dto;
  }
  execute(workflowId: string, actorId: string, input: ExecuteInput): Promise<BatchItemDto> {
    const attempt = this.executeItem(workflowId, actorId, input);
    this.active.add(attempt);
    void attempt.then(() => this.active.delete(attempt), () => this.active.delete(attempt));
    return attempt;
  }
  private async executeItem(workflowId: string, actorId: string, input: ExecuteInput): Promise<BatchItemDto> {
    this.identity(workflowId, actorId);
    if (!input || (input.reason !== undefined && typeof input.reason !== 'string')
      || (input.resend !== undefined && typeof input.resend !== 'boolean'))
      throw new CompensationError('INVALID_INPUT', 400);
    if (input.reason !== undefined && input.reason.trim().length > 500)
      throw new CompensationError('REASON_TOO_LONG', 400);
    if (!nonblank(input.configId)) throw new CompensationError('CONFIG_REQUIRED', 400);
    if (!nonblank(input.flowId) || typeof input.itemId !== 'string' || !/^[a-f0-9]{64}$/.test(input.itemId))
      throw new CompensationError('INVALID_ITEM_SELECTION', 400);
    const config = await this.source.config(workflowId, input.configId);
    if (!config) throw new CompensationError('CONFIG_NOT_FOUND', 404);
    const resend = input.resend === true;
    const snapshot = await this.source.snapshot(workflowId, input.flowId);
    if (!snapshot) throw new CompensationError('RUN_NOT_FOUND_IN_WORKFLOW', 404);
    if (fingerprint(snapshot, config, resend) !== input.itemId) throw new CompensationError('ITEM_SNAPSHOT_DRIFT', 409);
    const verdict = await this.inspect(snapshot, config, resend);
    if (verdict.status !== 'eligible') throw new CompensationError(verdict.reasons[0] ?? 'SELECTION_NOT_ELIGIBLE', 409);
    // Recheck every run/node/config value and the trial relation in one read-only
    // statement. Only explicit resend omits terminal-log existence, not other guards.
    // No distributed exclusivity is claimed.
    if (!await this.repo.current({ snapshot, config, resend })) throw new CompensationError('ITEM_SNAPSHOT_DRIFT', 409);
    this.identity(workflowId, actorId); // Shutdown during a slow read must not start a new POST.
    const rawBody = JSON.stringify(buildPayload(snapshot, config.include_node_output === 1));
    const headers = callbackHeaders(config.config_id, config.secret, rawBody, this.now());
    const timeoutMs = Math.min(30_000, Math.max(1, Number.isFinite(config.timeout_ms) ? config.timeout_ms : 5000));
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let status: number | null = null;
    try {
      const response = await Promise.race([
        this.options.transport({ url: config.url, rawBody, headers, timeoutMs, redirect: 'error', signal: controller.signal }),
        new Promise<never>((_, reject) => { timer = setTimeout(() => { controller.abort(); reject(new Error('Timeout')); }, timeoutMs); }),
      ]);
      status = Number.isInteger(response.status) && response.status >= 100 && response.status <= 599 ? response.status : null;
    } catch { /* Sent or possibly sent: record unknown; never leak transport exception content. */ }
    finally { clearTimeout(timer!); }
    const received = status !== null && status >= 200 && status < 300;
    const item: BatchItemDto = { itemId: input.itemId, flowId: input.flowId, runStatus: snapshot.run.status,
      notifyEvent: terminalCallback(snapshot.run.status)!.notifyEvent, state: received ? 'received' : 'unknown',
      reason: received ? 'HTTP_RECEIVED_NOT_BUSINESS_CONFIRMATION' : 'HTTP_OUTCOME_UNKNOWN',
      ...(status !== null ? { httpStatus: status } : {}), auditPending: false };
    try {
      await this.repo.recordAttempt({ workflowId, flowId: input.flowId, configId: config.config_id,
        configName: config.name, url: config.url, notifyEvent: item.notifyEvent! }, item);
    } catch {
      // No fake success and no background repair/retry. The browser must stop;
      // without a committed log neither a refresh nor a restart can recover this outcome.
      throw new CompensationAuditError({ ...item, state: 'unknown', reason: 'COMPENSATION_AUDIT_FAILED', auditPending: true });
    }
    return item;
  }
  tick(): Promise<void> { return Promise.resolve(); }
  async close(): Promise<void> {
    this.closed = true;
    await Promise.allSettled([...this.active]);
  }
  shutdown(): Promise<void> { return this.close(); }
}
