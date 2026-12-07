import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasAuditedRetryOwner } from './legacy-retry-write-fence.js';
import { hasResultSaveFailure } from './result-save-failure-marker.js';
import { exactRecoveryColumn, findRecoveryRetryReceipt, validRecoveryRunToken } from './run-recovery-retry-admission.js';

const WEB_RETRY_TTL_SECONDS = 600;
const MAX_CLAIM_FLOWS = 100;
export const MAX_WEB_RETRY_EPOCH = 2_147_483_647; // Physical MySQL INT, also used on SQLite for one contract.
const WEB_PREFIX = 'web-retry-';
const WEB_REQUEST_ID = /^web-retry-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const WEB_STATUSES = ['web_pending', 'web_claimed', 'web_completed', 'web_failed'] as const;
export const LEGACY_REQUEST_ID_SQL = `LOWER(request_id) NOT LIKE '${WEB_PREFIX}%'`;

export function hasWebRetryPrefix(value: unknown): boolean {
  return typeof value === 'string' && value.toLowerCase().startsWith(WEB_PREFIX);
}

export function validWebRetryRequestId(value: unknown): value is string {
  return typeof value === 'string' && value.length === 46 && WEB_REQUEST_ID.test(value);
}

export function validWebClaimFlows(value: unknown): value is string[] {
  return Array.isArray(value) && value.length > 0 && value.length <= MAX_CLAIM_FLOWS
    && Array.from(value).every(validRecoveryRunToken) && new Set(value).size === value.length;
}

function validScopeToken(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 255 && value === value.trim()
    && !/[\u0000-\u001f\u007f]/.test(value);
}

const validEpoch = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0
  && (value as number) < MAX_WEB_RETRY_EPOCH;

export type WebRetryEnvironment = 'pre' | 'prod';
function validEnvironment(value: unknown): value is WebRetryEnvironment { return value === 'pre' || value === 'prod'; }

type WebRetryScopeIdentity = Readonly<{ workflowId: string; originBotId: string; environment: WebRetryEnvironment }>;
export type WebRetryStatusInput = WebRetryScopeIdentity & Readonly<{ flowId: string; requestId: string; actorId: string }>;
type WebRetryScope = WebRetryScopeIdentity & Readonly<{ expectedEpoch: number }>;
export type WebRetryEnqueueInput = WebRetryScope & Readonly<{ flowId: string; nodeId: string; requestId: string; actorId: string }>;
export type WebRetryEnqueueOutcome = 'queued' | 'conflict';
export type WebRetryRequestStatus = 'queued' | 'admitted' | 'not_admitted' | 'expired';
export type WebRetryWorker = Readonly<{ claimEngine: string; originBotId: string; environment: WebRetryEnvironment }>;
export type WebRetryClaim = WebRetryWorker & Readonly<{ requestId: string }>;
export function validWebRetryWorker(value: unknown): value is WebRetryWorker {
  if (!value || typeof value !== 'object') return false;
  const scoped = value as Partial<WebRetryWorker>;
  return validRecoveryRunToken(scoped.claimEngine) && validScopeToken(scoped.originBotId) && validEnvironment(scoped.environment);
}
type ClaimRow = { request_id: string; flow_id: string; node_id: string;
  expected_epoch: number; workflow_id: string; origin_bot_id: string };

type MailboxRow = { id: number; request_id: string; flow_id: string; node_id: string | null; requester: string | null;
  options_json: string | null; claim_engine: string | null; status: typeof WEB_STATUSES[number] };
type MailboxRun = { workflow_id: string; origin_bot_id: string | null; parent_flow_id: string | null; root_flow_id: string | null;
  status: string; retry_epoch: number | null; completed_at: number | null };

const lock = (db: IDatabase) => db.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';
const currentTimestamp = (db: IDatabase) => db.dialect.driver === 'mysql2' ? 'CURRENT_TIMESTAMP' : 'unixepoch()';

/** Evaluate TTL on the database clock; claims never extend gmt_create. */
export function webRetryFreshSql(db: IDatabase): string {
  const now = currentTimestamp(db);
  return `gmt_create > ${db.dialect.driver === 'mysql2' ? `DATE_SUB(${now}, INTERVAL ${WEB_RETRY_TTL_SECONDS} SECOND)`
    : `(${now} - ${WEB_RETRY_TTL_SECONDS})`}`;
}

async function lockWebRetryRun(tx: IDatabase, flowId: string): Promise<MailboxRun | undefined> {
  const select = (root: 'root_flow_id' | 'NULL AS root_flow_id') => tx.query<MailboxRun>(`SELECT workflow_id, origin_bot_id,
    parent_flow_id, ${root}, status, retry_epoch, completed_at FROM flow_runs
    WHERE flow_id = ? AND ${exactRecoveryColumn(tx, 'flow_id')}${lock(tx)}`, [flowId, flowId]);
  try { return (await select('root_flow_id'))[0]; }
  catch (error) {
    // Only the exact absence of the additive root column is legacy compatible.
    const { code, message } = (error ?? {}) as { code?: string; message?: string };
    const missing = tx.dbType === 'sqlite' ? code === 'SQLITE_ERROR' && message === 'no such column: root_flow_id'
      : tx.dialect.driver === 'mysql2' && code === 'ER_BAD_FIELD_ERROR' && message === "Unknown column 'root_flow_id' in 'field list'";
    if (!missing) throw error;
    return (await select('NULL AS root_flow_id'))[0];
  }
}

async function readRequest(db: IDatabase, requestId: string, locked: boolean): Promise<MailboxRow | undefined> {
  // Select by the unique index's collation (also detects case-folded ID collisions at enqueue).
  const [row] = await db.query<MailboxRow>(`SELECT id, request_id, flow_id, node_id, requester, options_json, claim_engine, status
    FROM flow_retry_requests WHERE request_id = ?${locked ? lock(db) : ''}`, [requestId]);
  return row;
}

function readScope(row: MailboxRow): WebRetryScope | undefined {
  try {
    const value = JSON.parse(row.options_json ?? 'null') as Partial<WebRetryScope> | null;
    if (value && validEpoch(value.expectedEpoch) && validScopeToken(value.workflowId) && validScopeToken(value.originBotId)
      && validEnvironment(value.environment)) {
      return { expectedEpoch: value.expectedEpoch, workflowId: value.workflowId, originBotId: value.originBotId, environment: value.environment };
    }
  } catch { /* Invalid rows have no authority. */ }
  return undefined;
}

function toClaim(row: MailboxRow, authority: Pick<WebRetryWorker, 'originBotId' | 'environment'>): ClaimRow | undefined {
  const scope = readScope(row);
  if (scope?.environment !== authority.environment || scope?.originBotId !== authority.originBotId) return;
  if (!scope || !validWebRetryRequestId(row.request_id) || !validRecoveryRunToken(row.flow_id) || !validRecoveryRunToken(row.node_id)) return;
  return { request_id: row.request_id, flow_id: row.flow_id, node_id: row.node_id,
    expected_epoch: scope.expectedEpoch, workflow_id: scope.workflowId, origin_bot_id: scope.originBotId };
}

/** Call under parent lock. Expired unadmitted Web rows do not monopolize the run. */
export async function hasOpenWebRetry(tx: IDatabase, flowId: string, exceptId?: number): Promise<boolean> {
  // Ownership checks follow the legacy mailbox collation so a case-folded
  // alias cannot start a legacy retry of the same run beside a Web request.
  return (await tx.query(`SELECT 1 FROM flow_retry_requests WHERE flow_id = ?
    AND status IN ('web_pending','web_claimed') AND ${webRetryFreshSql(tx)}${exceptId === undefined ? '' : ' AND id <> ?'}
    LIMIT 1${lock(tx)}`, exceptId === undefined ? [flowId] : [flowId, exceptId])).length > 0;
}

async function hasCompetingRetry(tx: IDatabase, flowId: string, exceptId?: number): Promise<boolean> {
  if (await hasAuditedRetryOwner(tx, flowId) || await hasOpenWebRetry(tx, flowId, exceptId)) return true;
  return (await tx.query(`SELECT 1 FROM flow_retry_requests WHERE flow_id = ?
    AND status IN ('pending','claimed') LIMIT 1${lock(tx)}`, [flowId])).length > 0;
}

function sameRootScope(run: MailboxRun, claim: ClaimRow): boolean {
  return run.parent_flow_id === null && run.root_flow_id === null && run.workflow_id === claim.workflow_id && run.origin_bot_id === claim.origin_bot_id;
}

async function retryTargetIsCurrent(tx: IDatabase, run: MailboxRun, claim: ClaimRow, exceptId?: number): Promise<boolean> {
  if (!sameRootScope(run, claim) || run.status !== 'failed' || run.completed_at == null || run.completed_at <= 0
    || (run.retry_epoch ?? 0) !== claim.expected_epoch || await hasResultSaveFailure(tx, claim.flow_id)
    || await hasCompetingRetry(tx, claim.flow_id, exceptId)) return false;
  const [latest] = await tx.query<{ status: string; workflow_id: string }>(`SELECT status, workflow_id FROM node_executions
    WHERE flow_id = ? AND ${exactRecoveryColumn(tx, 'flow_id')} AND ${exactRecoveryColumn(tx, 'node_id')}
    ORDER BY started_at DESC, id DESC LIMIT 1${lock(tx)}`, [claim.flow_id, claim.flow_id, claim.node_id]);
  return latest?.status === 'failed' && latest.workflow_id === claim.workflow_id;
}

type WebAdmission = { kind: 'admit'; rowId: number; nodeId: string } | { kind: 'replay' } | { kind: 'not_admitted' };

/** Parent lock must be held. A definitive negative requires an exact claim and no receipt. */
export async function readWebRetryAdmission(tx: IDatabase, flowId: string, web: WebRetryClaim, nextEpoch: number,
  next: Record<string, unknown>): Promise<WebAdmission | undefined> {
  if (!validWebRetryWorker(web) || ['recoveryRetryTargetNodeId', 'recoveryRetryScope', 'subworkflowMeta', 'fanoutOrigin', 'subworkflowFanouts',
    '_fanoutIdentity', '_fanoutRevision'].some(key => Object.hasOwn(next, key))) return;
  const run = await lockWebRetryRun(tx, flowId);
  const row = await readRequest(tx, web.requestId, true);
  if (!run || !row || row.request_id !== web.requestId || row.flow_id !== flowId || row.claim_engine !== web.claimEngine
    || !['web_claimed', 'web_completed', 'web_failed'].includes(row.status)) return;
  const claim = toClaim(row, web);
  if (!claim || claim.expected_epoch + 1 !== nextEpoch || next.workflowId !== claim.workflow_id
    || next.originBotId !== claim.origin_bot_id || next.webRetryTargetNodeId !== claim.node_id) return;
  // Check the original receipt before current eligibility or expiry. If it exists
  // but the generation no longer allows replay, don't claim it never admitted.
  const recovery = { requestId: claim.request_id, nodeId: claim.node_id };
  if (await findRecoveryRetryReceipt(tx, { flowId, workflowId: claim.workflow_id }, nextEpoch, recovery)) {
    if (row.status !== 'web_failed' && sameRootScope(run, claim) && run.status === 'running'
      && run.retry_epoch === nextEpoch && run.completed_at === null && !await hasResultSaveFailure(tx, flowId)
      && !await hasAuditedRetryOwner(tx, flowId)) return { kind: 'replay' };
    return;
  }
  if (row.status === 'web_completed') return; // Inconsistent ledger, not safe to infer non-admission.
  if (row.status === 'web_failed' || !await retryTargetIsCurrent(tx, run, claim, row.id)) return { kind: 'not_admitted' };
  // The checkpoint CAS enforces expiry at the moment of the write.
  return { kind: 'admit', rowId: row.id, nodeId: claim.node_id };
}

function requestIdCollision(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  const { code, errno, sqlMessage } = error as Error & { code?: string; errno?: number; sqlMessage?: string };
  if (code === 'SQLITE_CONSTRAINT_UNIQUE') return error.message === 'UNIQUE constraint failed: flow_retry_requests.request_id';
  if (code !== 'ER_DUP_ENTRY' && errno !== 1062) return false;
  const key = /\bfor key ['`"]([^'`"]+)['`"]$/i.exec(sqlMessage ?? error.message)?.[1];
  return key === 'uk_flow_retry_requests_request_id' || key === 'flow_retry_requests.uk_flow_retry_requests_request_id';
}

export class RunIdRetryMailboxRepository {
  constructor(private readonly db: IDatabase) {}

  async enqueue(input: WebRetryEnqueueInput): Promise<WebRetryEnqueueOutcome> {
    const { flowId, nodeId, requestId, actorId, expectedEpoch, workflowId, originBotId, environment } = input;
    if (!validWebRetryRequestId(requestId) || !validRecoveryRunToken(flowId) || !validRecoveryRunToken(nodeId)
      || !validEpoch(expectedEpoch) || !validEnvironment(environment) || !validScopeToken(workflowId) || !validScopeToken(originBotId) || !validScopeToken(actorId)) return 'conflict';
    try {
      return await this.db.transaction(async tx => {
        const run = await lockWebRetryRun(tx, flowId);
        if (!run) return 'conflict';
        const previous = await readRequest(tx, requestId, true);
        if (previous) {
          const scope = readScope(previous);
          // An exact enqueue replay acknowledges the original row, never reopens or extends it.
          return WEB_STATUSES.includes(previous.status) && previous.request_id === requestId && previous.flow_id === flowId
            && previous.node_id === nodeId && previous.requester === actorId && scope?.expectedEpoch === expectedEpoch
            && scope.workflowId === workflowId && scope.originBotId === originBotId && scope.environment === environment ? 'queued' : 'conflict';
        }
        const claim = { request_id: requestId, flow_id: flowId, node_id: nodeId, expected_epoch: expectedEpoch,
          workflow_id: workflowId, origin_bot_id: originBotId };
        if (!await retryTargetIsCurrent(tx, run, claim)) return 'conflict';
        const stamp = currentTimestamp(tx);
        const result = await tx.exec(`INSERT INTO flow_retry_requests
          (request_id, flow_id, node_id, requester, options_json, status, attempts, gmt_create, gmt_modified)
          VALUES (?, ?, ?, ?, ?, 'web_pending', 0, ${stamp}, ${stamp})`,
        [requestId, flowId, nodeId, actorId, JSON.stringify({ expectedEpoch, workflowId, originBotId, environment })]);
        if (result.affectedRows !== 1) throw new Error('Web retry request was not persisted');
        return 'queued';
      });
    } catch (error) {
      if (requestIdCollision(error)) return 'conflict';
      throw error;
    }
  }

  /** Read-only for the submitting actor. Only a locked receipt/TTL check can prove no admission. */
  async readStatus(input: WebRetryStatusInput): Promise<WebRetryRequestStatus | undefined> {
    const { flowId, requestId, actorId, workflowId, originBotId } = input;
    if (!validWebRetryRequestId(requestId) || !validRecoveryRunToken(flowId) || !validScopeToken(actorId) || !validEnvironment(input.environment)) return;
    return this.db.transaction(async tx => {
      const run = await lockWebRetryRun(tx, flowId);
      const row = await readRequest(tx, requestId, true);
      if (!run || !row || row.request_id !== requestId || row.flow_id !== flowId || row.requester !== actorId || !WEB_STATUSES.includes(row.status)) return;
      const claim = toClaim(row, input);
      if (!claim || !sameRootScope(run, claim) || claim.workflow_id !== workflowId || claim.origin_bot_id !== originBotId) return;
      if (await findRecoveryRetryReceipt(tx, { flowId, workflowId }, claim.expected_epoch + 1, { requestId, nodeId: claim.node_id })) return 'admitted';
      if (row.status === 'web_completed') return; // Inconsistent data, not proof of non-admission.
      if (row.status === 'web_failed') return 'not_admitted';
      const fresh = await tx.query(`SELECT 1 FROM flow_retry_requests WHERE id = ? AND ${webRetryFreshSql(tx)}${lock(tx)}`, [row.id]);
      return fresh.length ? 'queued' : 'expired';
    });
  }

  async claim(flowIds: string[], worker: WebRetryWorker): Promise<ClaimRow[]> {
    if (!validWebClaimFlows(flowIds) || !validWebRetryWorker(worker)) throw new Error('Invalid Web retry claim');
    const candidates = await this.db.query<{ flow_id: string; request_id: string }>(`SELECT flow_id, request_id FROM flow_retry_requests
      WHERE flow_id IN (${flowIds.map(() => '?').join(',')}) AND status = 'web_pending' AND ${webRetryFreshSql(this.db)}`, flowIds);
    const exactFlows = new Set(flowIds);
    // Stable parent lock order for overlapping batches. The outer read is only a discovery hint.
    const exactCandidates = candidates.filter(row => exactFlows.has(row.flow_id))
      .sort((a, b) => a.flow_id < b.flow_id ? -1 : a.flow_id > b.flow_id ? 1 : 0);
    if (!exactCandidates.length) return [];
    return this.db.transaction(async tx => {
      const claimed: ClaimRow[] = [];
      for (const candidate of exactCandidates) {
        const run = await lockWebRetryRun(tx, candidate.flow_id);
        if (!run) continue;
        const row = await readRequest(tx, candidate.request_id, true);
        if (!row || row.request_id !== candidate.request_id || row.flow_id !== candidate.flow_id || row.status !== 'web_pending') continue;
        const claim = toClaim(row, worker);
        if (!claim || !await retryTargetIsCurrent(tx, run, claim, row.id)) continue;
        const stamp = currentTimestamp(tx);
        const nowSeconds = tx.dialect.driver === 'mysql2' ? 'UNIX_TIMESTAMP()' : stamp;
        const { affectedRows } = await tx.exec(`UPDATE flow_retry_requests SET status = 'web_claimed', claim_engine = ?,
          claimed_at = ${nowSeconds}, gmt_modified = ${stamp}
          WHERE id = ? AND status = 'web_pending' AND ${webRetryFreshSql(tx)}`, [worker.claimEngine, row.id]);
        if (affectedRows === 1) claimed.push(claim);
        else if (affectedRows !== 0) throw new Error('Invalid Web retry claim affectedRows');
      }
      return claimed;
    });
  }

  async complete(requestId: string, worker: WebRetryWorker, ok: boolean): Promise<boolean> {
    if (!validWebRetryRequestId(requestId) || !validWebRetryWorker(worker) || typeof ok !== 'boolean') return false;
    const candidate = await readRequest(this.db, requestId, false);
    if (!candidate || candidate.request_id !== requestId) return false;
    return this.db.transaction(async tx => {
      if (!await lockWebRetryRun(tx, candidate.flow_id)) return false;
      const row = await readRequest(tx, requestId, true);
      if (!row || row.request_id !== requestId || row.flow_id !== candidate.flow_id || row.claim_engine !== worker.claimEngine) return false;
      const claim = toClaim(row, worker);
      if (!claim) return false;
      const status = ok ? 'web_completed' : 'web_failed';
      if (row.status === status) return true;
      if (row.status !== 'web_claimed') return false;
      const admitted = await findRecoveryRetryReceipt(tx, { flowId: claim.flow_id, workflowId: claim.workflow_id }, claim.expected_epoch + 1,
        { requestId, nodeId: claim.node_id });
      // ok acknowledges admission, not the eventual business result. A definite failure settles only an unadmitted claim.
      if (ok !== admitted) return false;
      const { affectedRows } = await tx.exec(`UPDATE flow_retry_requests SET status = ?, gmt_modified = ${currentTimestamp(tx)}
        WHERE id = ? AND status = 'web_claimed'`, [status, row.id]);
      if (affectedRows !== 1) throw new Error('Web retry settlement was not persisted');
      return true;
    });
  }
}
