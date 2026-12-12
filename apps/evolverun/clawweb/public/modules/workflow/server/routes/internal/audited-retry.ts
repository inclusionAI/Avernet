import { Router, type Request, type Response } from 'express';
import { asyncHandler } from '@avernet/clawweb-shared/server/middleware/async-handler';
import { AuditedRetryError, isExpectedClaimGeneration, type AuditedRetryDagLedger, type AuditedRetryLedger, type RetryRequestIdentity } from '../../contracts/audited-retry.js';

import { AUDITED_RETRY_NODE_DISPATCH_TYPE, AUDITED_RETRY_NODE_OUTCOME_UNKNOWN_TYPE, isRetryNodeOutcome, type AuditedRetryNodeExecution } from '../../contracts/audited-retry-node.js';
import { AUDITED_RETRY_ABORT_TYPE, AUDITED_RETRY_FINISH_TYPE, isAuditedRetryAbortInput, isAuditedRetryFinishInput, type AuditedRetryCloseout } from '../../contracts/audited-retry-closeout.js';
import { isAuditedApprovalCardCreate, type AuditedRetryApprovalExecution } from '../../contracts/audited-retry-approval.js';
import type { RetryAuditIngestion, RetryAuditProducerScope } from '../../contracts/retry-audit-ingestion.js';

/** Composition root must authenticate the caller and authorize this run independently of the envelope. */
export type AuditedRetryDelivery = {
  ledger: AuditedRetryLedger;
  dag?: { ledger: AuditedRetryDagLedger; enabled(flowId: string, engineId: string): boolean };
  authorize(req: Request, flowId: string, operation: 'register' | 'claim' | 'admit' | 'target_attempts'): Promise<{ engineId: string } | null>;
};

export type RetryAuditDelivery = {
  store: RetryAuditIngestion;
  /** Independently authorize the run, retry and producer for an authenticated stable engine principal. */
  authorize(req: Request, scope: RetryAuditProducerScope, operation: 'register' | 'ingest'): Promise<{ engineId: string } | null>;
};

type NodeOperation = 'grant' | 'register_node' | 'dispatch_node' | 'unknown_node_outcome' | 'complete_node' | 'approval_card' | 'read_approval_card';
export type AuditedRetryNodeDelivery = {
  store: AuditedRetryNodeExecution & Partial<AuditedRetryApprovalExecution>;
  /** Authenticate the engine and authorize both path identities independently of the body. */
  authorize(req: Request, scope: RetryRequestIdentity, operation: NodeOperation): Promise<{ engineId: string } | null>;
};

export type AuditedRetryCloseoutDelivery = {
  store: AuditedRetryCloseout;
  /** Authenticate a stable engine principal and authorize both path identities independently of the body. */
  authorize(req: Request, scope: RetryRequestIdentity, operation: 'finish' | 'abort'): Promise<{ engineId: string } | null>;
};

type Body = Record<string, unknown>;
const registerKeys = ['type', 'retry_id', 'node_id', 'reason'];
const claimKeys = ['type', 'claim_token', 'lease_ms', 'expected_claim_generation'];
const admitKeys = ['type', 'retry_id', 'claim_token', 'previous_epoch', 'retry_epoch', 'state_json', 'definition_digest', 'native_revision'];
const ownerKeys = ['type', 'retry_epoch', 'execution_token'];
const finishKeys = [...ownerKeys, 'execution_id', 'state_json', 'outcome'];
const abortKeys = ['type', 'retry_epoch', 'claim_token', 'outcome', 'error_code'];
const grantKeys = [...ownerKeys, 'claim_token'];
const nodeRegisterKeys = [...ownerKeys, 'node_id', 'attempt', 'executor_type', 'input_json'];
const nodeDispatchKeys = [...ownerKeys, 'node_execution_id', 'expected_version'];
const nodeCompleteKeys = [...nodeDispatchKeys, 'status', 'output_json', 'error_text', 'duration_ms'];
const v2OnlyKeys = ['retry_id', 'claim_token', 'lease_ms', 'expected_claim_generation', 'previous_epoch', 'definition_digest', 'native_revision', 'execution_token'];
const bodyObject = (value: unknown): value is Body => value !== null && typeof value === 'object' && !Array.isArray(value);
const exactKeys = (b: Body, keys: string[]) => Object.keys(b).length === keys.length && keys.every(k => Object.hasOwn(b, k));
const invalid = () => new AuditedRetryError('invalid_request');

/** A malformed v2 envelope must not fall back to v1, even on a disabled server. */
export function hasAuditedRetryEnvelope(b: unknown): boolean {
  return bodyObject(b) && ((Object.hasOwn(b, 'type') && typeof b.type === 'string' && b.type.startsWith('audited-retry.'))
    || v2OnlyKeys.some(k => Object.hasOwn(b, k)));
}

async function respond(res: Response, operation: string, perform?: () => Promise<unknown>): Promise<void> {
  res.set('Cache-Control', 'no-store');
  if (!perform) { res.status(503).json({ success: false, code: 'audited_retry_unavailable' }); return; }
  try {
    const data = await perform();
    res.json({ success: true, data });
  } catch (error) {
    if (!(error instanceof AuditedRetryError)) {
      // Neither checkpoints, node data nor request secrets belong in diagnostics.
      console.error('[audited-retry] %s persistence unavailable', operation);
      res.status(503).json({ success: false, code: 'retry_persistence_unavailable' }); return;
    }
    const status = error.code === 'invalid_request' ? 400
      : ['run_not_found', 'retry_not_found', 'producer_not_found'].includes(error.code) ? 404 : 409;
    res.status(status).json({ success: false, code: error.code });
  }
}

function route(delivery: AuditedRetryDelivery | undefined, operation: 'register' | 'claim' | 'admit',
  perform: (ledger: AuditedRetryLedger, flowId: string, engineId: string, b: Body, req: Request) => Promise<unknown>,
) {
  return (req: Request, res: Response) => respond(res, operation, delivery && (async () => {
    const flowId = String(req.params.flowId);
    const principal = await delivery.authorize(req, flowId, operation);
    if (!principal) throw new AuditedRetryError('run_not_found');
    if (!bodyObject(req.body)) throw invalid();
    const dag = delivery.dag;
    const selectDag = operation === 'admit' && dag?.enabled(flowId, principal.engineId);
    const ledger: AuditedRetryLedger = selectDag ? { register: input => dag.ledger.register(input),
      claim: input => dag.ledger.claim(input), readTargetAttempts: input => dag.ledger.readTargetAttempts(input),
      admit: input => dag.ledger.admitDag(input) } : delivery.ledger;
    return perform(ledger, flowId, principal.engineId, req.body, req);
  }));
}

function auditRoute(audit: RetryAuditDelivery | undefined, operation: 'register' | 'ingest') {
  return (req: Request, res: Response) => respond(res, `audit_${operation}`, audit && (async () => {
    const scope = { flowId: String(req.params.flowId), retryId: String(req.params.retryId), producerId: String(req.params.producerId) };
    const principal = await audit.authorize(req, scope, operation);
    if (!principal) throw new AuditedRetryError('run_not_found');
    const input = { ...scope, engineId: principal.engineId };
    const body: unknown = req.body;
    if (!bodyObject(body)) throw invalid();
    if (operation === 'register') {
      if (!exactKeys(body, ['type']) || body.type !== 'audited-retry.audit-producer.v2') throw invalid();
      return audit.store.register(input);
    }
    if (!exactKeys(body, ['type', 'event']) || body.type !== 'audited-retry.audit-event.v2') throw invalid();
    return audit.store.ingest(input, body.event);
  }));
}

function nodeRoute(delivery: AuditedRetryNodeDelivery | undefined, operation: NodeOperation) {
  return (req: Request, res: Response) => respond(res, operation, delivery && (async () => {
    const scope = { flowId: String(req.params.flowId), retryId: String(req.params.retryId) };
    const principal = await delivery.authorize(req, scope, operation);
    if (!principal) throw new AuditedRetryError('run_not_found');
    const b: unknown = req.body;
    if (!bodyObject(b) || typeof b.retry_epoch !== 'number' || typeof b.execution_token !== 'string') throw invalid();
    const owner = { ...scope, engineId: principal.engineId, retryEpoch: b.retry_epoch, executionToken: b.execution_token };
    if (operation === 'grant') {
      if (!exactKeys(b, grantKeys) || b.type !== 'audited-retry.execution-owner.v2' || typeof b.claim_token !== 'string') throw invalid();
      return delivery.store.grant({ ...owner, claimToken: b.claim_token });
    }
    const input = { ...owner, executionId: String(req.params.executionId) };
    const nullableString = (value: unknown): value is string | null => value === null || typeof value === 'string';
    const nullableNumber = (value: unknown): value is number | null => value === null || typeof value === 'number';
    if (operation === 'register_node') {
      if (!exactKeys(b, nodeRegisterKeys) || b.type !== 'audited-retry.node-register.v2' || typeof b.node_id !== 'string'
        || typeof b.attempt !== 'number' || !nullableString(b.executor_type)
        || !nullableString(b.input_json)) throw invalid();
      return delivery.store.registerNode({ ...input, nodeId: b.node_id, attempt: b.attempt, executorType: b.executor_type, inputJson: b.input_json });
    }
    if (operation === 'approval_card' || operation === 'read_approval_card') {
      const create = operation === 'approval_card';
      const type = create ? 'audited-retry.approval-card-create.v2' : 'audited-retry.approval-card-read.v2';
      const keys = [...nodeDispatchKeys, 'correlation_key', 'provider_namespace', ...(create ? ['card'] : [])];
      if (!exactKeys(b, keys) || b.type !== type || b.expected_version !== 1 || typeof b.correlation_key !== 'string'
        || typeof b.provider_namespace !== 'string' || typeof b.node_execution_id !== 'number' || !Number.isSafeInteger(b.node_execution_id)
        || b.node_execution_id < 1 || (create && !isAuditedApprovalCardCreate(b.card))) throw invalid();
      if (!delivery.store.approvalCard) throw new AuditedRetryError('run_not_found');
      return { card: await delivery.store.approvalCard({ ...input, nodeExecutionId: b.node_execution_id, expectedVersion: 1,
        correlationKey: b.correlation_key, providerNamespace: b.provider_namespace }, create && isAuditedApprovalCardCreate(b.card) ? b.card : undefined) };
    }
    if (operation === 'dispatch_node' || operation === 'unknown_node_outcome') {
      const type = operation === 'dispatch_node' ? AUDITED_RETRY_NODE_DISPATCH_TYPE : AUDITED_RETRY_NODE_OUTCOME_UNKNOWN_TYPE;
      if (!exactKeys(b, nodeDispatchKeys) || b.type !== type || b.expected_version !== 1
        || typeof b.node_execution_id !== 'number' || !Number.isSafeInteger(b.node_execution_id) || b.node_execution_id <= 0) throw invalid();
      const association = { ...input, nodeExecutionId: b.node_execution_id, expectedVersion: 1 as const };
      return operation === 'dispatch_node' ? delivery.store.authorizeDispatch(association) : delivery.store.recordUnknownOutcome(association);
    }
    if (!exactKeys(b, nodeCompleteKeys) || b.type !== 'audited-retry.node-complete.v2' || typeof b.node_execution_id !== 'number'
      || typeof b.expected_version !== 'number' || !isRetryNodeOutcome(b.status) || !nullableString(b.output_json)
      || !nullableString(b.error_text) || !nullableNumber(b.duration_ms)) throw invalid();
    return delivery.store.completeNode({ ...input, nodeExecutionId: b.node_execution_id, expectedVersion: b.expected_version,
      status: b.status, outputJson: b.output_json, errorText: b.error_text, durationMs: b.duration_ms });
  }));
}

function closeoutRoute(delivery: AuditedRetryCloseoutDelivery | undefined, operation: 'finish' | 'abort') {
  return (req: Request, res: Response) => respond(res, operation, delivery && (async () => {
    const scope = { flowId: String(req.params.flowId), retryId: String(req.params.retryId) };
    const principal = await delivery.authorize(req, scope, operation);
    if (!principal) throw new AuditedRetryError('run_not_found');
    const b: unknown = req.body;
    if (!bodyObject(b)) throw invalid();
    if (operation === 'abort') {
      if (!exactKeys(b, abortKeys) || b.type !== AUDITED_RETRY_ABORT_TYPE) throw invalid();
      const input = { ...scope, engineId: principal.engineId, retryEpoch: b.retry_epoch, claimToken: b.claim_token,
        outcome: b.outcome, errorCode: b.error_code };
      if (!isAuditedRetryAbortInput(input)) throw invalid();
      return delivery.store.abort(input);
    }
    if (!exactKeys(b, finishKeys) || b.type !== AUDITED_RETRY_FINISH_TYPE) throw invalid();
    const input = { ...scope, engineId: principal.engineId, retryEpoch: b.retry_epoch, executionToken: b.execution_token,
      executionId: b.execution_id, checkpointJson: b.state_json, outcome: b.outcome };
    if (!isAuditedRetryFinishInput(input)) throw invalid();
    return delivery.store.finish(input);
  }));
}

export function createAuditedRetryRouter(delivery?: AuditedRetryDelivery, audit?: RetryAuditDelivery, nodes?: AuditedRetryNodeDelivery,
  closeout?: AuditedRetryCloseoutDelivery): Router {
  const router = Router();
  router.post('/:flowId/retry-registrations', asyncHandler(route(delivery, 'register', async (ledger, flowId, _engineId, b) => {
    if (!exactKeys(b, registerKeys) || b.type !== 'audited-retry.register.v2' || typeof b.retry_id !== 'string'
      || typeof b.node_id !== 'string' || (b.reason !== null && typeof b.reason !== 'string')) throw invalid();
    return ledger.register({ flowId, retryId: b.retry_id, nodeId: b.node_id, reason: typeof b.reason === 'string' ? b.reason : null });
  })));
  router.put('/:flowId/retry-registrations/:retryId/claim', asyncHandler(route(delivery, 'claim', async (ledger, flowId, engineId, b, req) => {
    if (!exactKeys(b, claimKeys) || b.type !== 'audited-retry.claim.v2' || typeof b.claim_token !== 'string'
      || typeof b.lease_ms !== 'number' || !isExpectedClaimGeneration(b.expected_claim_generation)) throw invalid();
    return ledger.claim({ flowId, retryId: String(req.params.retryId), engineId, leaseMs: b.lease_ms,
      claimToken: b.claim_token, expectedClaimGeneration: b.expected_claim_generation });
  })));
  router.put('/:flowId/retry-resume/v2', asyncHandler(route(delivery, 'admit', async (ledger, flowId, engineId, b) => {
    if (!exactKeys(b, admitKeys) || b.type !== 'audited-retry.admit.v2' || typeof b.retry_id !== 'string'
      || typeof b.claim_token !== 'string' || typeof b.previous_epoch !== 'number' || b.retry_epoch !== b.previous_epoch + 1
      || typeof b.state_json !== 'string' || typeof b.definition_digest !== 'string' || typeof b.native_revision !== 'string') throw invalid();
    return ledger.admit({ flowId, retryId: b.retry_id, claimToken: b.claim_token, engineId, previousEpoch: b.previous_epoch,
      checkpointJson: b.state_json, definitionDigest: b.definition_digest, nativeRevision: b.native_revision });
  })));
  const producerPath = '/:flowId/retry-registrations/:retryId/audit-producers/:producerId';
  router.put(producerPath, asyncHandler(auditRoute(audit, 'register')));
  router.post(`${producerPath}/events`, asyncHandler(auditRoute(audit, 'ingest')));
  const retryPath = '/:flowId/retry-registrations/:retryId';
  router.get(`${retryPath}/target-attempts`, asyncHandler((req, res) => respond(res, 'target_attempts', delivery && (async () => {
    const flowId = String(req.params.flowId);
    const principal = await delivery.authorize(req, flowId, 'target_attempts');
    if (!principal) throw new AuditedRetryError('run_not_found');
    const contentLength = req.headers['content-length'];
    if (req.body !== undefined || (contentLength !== undefined && contentLength !== '0')
      || req.headers['transfer-encoding'] !== undefined || Object.keys(req.query).length !== 0) throw invalid();
    return delivery.ledger.readTargetAttempts({ flowId, retryId: String(req.params.retryId), engineId: principal.engineId });
  }))));
  router.get(`${retryPath}/dag-attempts`, asyncHandler((req, res) => respond(res, 'dag_attempts', delivery?.dag && (async () => {
    const flowId = String(req.params.flowId);
    const principal = await delivery.authorize(req, flowId, 'target_attempts');
    if (!principal || !delivery.dag!.enabled(flowId, principal.engineId)) throw new AuditedRetryError('run_not_found');
    const contentLength = req.headers['content-length'];
    if (req.body !== undefined || (contentLength !== undefined && contentLength !== '0')
      || req.headers['transfer-encoding'] !== undefined || Object.keys(req.query).length !== 0) throw invalid();
    return delivery.dag!.ledger.prepareDag({ flowId, retryId: String(req.params.retryId), engineId: principal.engineId });
  }))));
  const nodePath = `${retryPath}/node-executions/:executionId`;
  router.put(`${retryPath}/execution-owner`, asyncHandler(nodeRoute(nodes, 'grant')));
  router.post(nodePath, asyncHandler(nodeRoute(nodes, 'register_node')));
  router.put(`${nodePath}/dispatch`, asyncHandler(nodeRoute(nodes, 'dispatch_node')));
  router.put(`${nodePath}/outcome-unknown`, asyncHandler(nodeRoute(nodes, 'unknown_node_outcome')));
  router.put(`${nodePath}/completion`, asyncHandler(nodeRoute(nodes, 'complete_node')));
  router.put(`${nodePath}/approval-card`, asyncHandler(nodeRoute(nodes, 'approval_card')));
  router.put(`${nodePath}/approval-card/read`, asyncHandler(nodeRoute(nodes, 'read_approval_card')));
  router.put(`${retryPath}/finish`, asyncHandler(closeoutRoute(closeout, 'finish')));
  router.put(`${retryPath}/abort`, asyncHandler(closeoutRoute(closeout, 'abort')));
  return router;
}
