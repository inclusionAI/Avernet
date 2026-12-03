import type { RequestHandler } from 'express';
import type { NodeExecutionRepository } from '../../repositories/node-execution-repository.js';
import { readDispatchContext, type ResultSaveBlockInput, type ResultSaveBlockOutcome } from '../../repositories/node-result-save-block.js';
import type { ResultSaveFailedInput } from '../../repositories/node-result-save-failed.js';
import type { ResultSaveDispatchInput } from '../../repositories/node-result-save-dispatch.js';
import { FENCED_RETRY_PROTOCOL } from '../../repositories/recovery-result-save-reservation.js';
import { apiLog } from '../internal-logger.js';

export const NODE_RESULT_SAVE_BLOCK_PATH = '/:flowId/:nodeId/:attempt/result-save-blocked';
export const NODE_RESULT_SAVE_FAILED_PATH = '/:flowId/:nodeId/:attempt/result-save-failed';
export const NODE_RESULT_SAVE_DISPATCH_PATH = '/:flowId/:nodeId/:attempt/result-save-dispatch';
export const NODE_RECOVERY_RESULT_SAVE_DISPATCH_PATH = '/:flowId/:nodeId/:attempt/recovery-result-save-dispatch';
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

function validId(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 255 && value.trim().length > 0 && value !== '.' && value !== '..'
    && !/[\u0000-\u001f\u007f]/.test(value) && Buffer.from(value).toString() === value;
}

function parseNodeAttempt(params: Record<string, unknown>): Pick<ResultSaveBlockInput, 'flowId' | 'nodeId' | 'attempt'> | undefined {
  const { flowId, nodeId, attempt } = params;
  if (!validId(flowId) || !validId(nodeId) || typeof attempt !== 'string' || !/^[1-9]\d{0,15}$/.test(attempt)) return;
  const attemptNumber = Number(attempt);
  if (Number.isSafeInteger(attemptNumber)) return { flowId, nodeId, attempt: attemptNumber };
}

function parseRequest(params: Record<string, unknown>, body: Record<string, unknown>): ResultSaveBlockInput | undefined {
  const identity = parseNodeAttempt(params);
  if (!identity || !Object.hasOwn(body, 'retry_epoch') || !Object.hasOwn(body, 'dispatch_token')) return;
  const { retry_epoch, dispatch_token } = body;
  if (typeof retry_epoch !== 'number' || !Number.isSafeInteger(retry_epoch) || retry_epoch < 0
    || typeof dispatch_token !== 'string' || dispatch_token.length !== 36 || !uuid.test(dispatch_token)) return;
  return { ...identity, retryEpoch: retry_epoch, dispatchToken: dispatch_token };
}

const startFields = [
  'node_title', 'progress_message', 'input_json', 'session_key', 'session_id', 'embedded_session_key',
  'system_context_json', 'resolved_prompt',
] as const;
const dispatchFields = new Set<string>(['retry_epoch', 'dispatch_token', 'workflow_id', 'executor_type', ...startFields]);

function parseDispatchRequest(params: Record<string, unknown>, body: Record<string, unknown>): ResultSaveDispatchInput | undefined {
  const input = parseRequest(params, body);
  const { workflow_id, executor_type } = body;
  if (!input || !validId(workflow_id) || !validId(executor_type) || Object.keys(body).some(key => !dispatchFields.has(key))) return;
  const metadata: Partial<Record<typeof startFields[number], string | null>> = {};
  for (const key of startFields) {
    if (!Object.hasOwn(body, key)) continue;
    const value = body[key];
    if (value === null) { metadata[key] = null; continue; }
    if (typeof value !== 'string' || Buffer.from(value).toString() !== value) return;
    if ((key === 'node_title' || key === 'session_key' || key === 'session_id') && [...value].length > 255) return;
    metadata[key] = value;
  }
  const systemContext = readDispatchContext(metadata.system_context_json);
  if (typeof metadata.system_context_json === 'string' && !systemContext) return;
  return { ...input, workflowId: workflow_id, executorType: executor_type, nodeTitle: metadata.node_title,
    progressMessage: metadata.progress_message, inputJson: metadata.input_json, sessionKey: metadata.session_key,
    sessionId: metadata.session_id, embeddedSessionKey: metadata.embedded_session_key, systemContext, resolvedPrompt: metadata.resolved_prompt };
}

function parseFailedRequest(params: Record<string, unknown>, body: Record<string, unknown>): ResultSaveFailedInput | undefined {
  const input = parseRequest(params, body);
  if (!input || Object.keys(body).some(key => !['retry_epoch', 'dispatch_token', 'targets', 'state_json'].includes(key))) return;
  const { targets, state_json } = body;
  if (state_json !== undefined && (typeof state_json !== 'string' || Buffer.from(state_json).toString() !== state_json || !readDispatchContext(state_json))) return;
  if (targets === undefined) return { ...input, stateJson: state_json as string | undefined };
  if (!Array.isArray(targets) || !targets.length || targets.length > 1000) return;
  const parsed: NonNullable<ResultSaveFailedInput['targets']>[number][] = [];
  for (const target of targets) {
    if (!target || typeof target !== 'object' || Array.isArray(target) || Object.keys(target).length !== 3
      || !Object.hasOwn(target, 'node_id') || !Object.hasOwn(target, 'attempt') || !Object.hasOwn(target, 'dispatch_token')
      || !validId(target.node_id) || typeof target.attempt !== 'number' || !Number.isSafeInteger(target.attempt) || target.attempt <= 0
      || typeof target.dispatch_token !== 'string' || target.dispatch_token.length !== 36 || !uuid.test(target.dispatch_token)) return;
    parsed.push({ nodeId: target.node_id, attempt: target.attempt, dispatchToken: target.dispatch_token });
  }
  if (new Set(parsed.map(t => t.nodeId)).size !== parsed.length
    || !parsed.some(t => t.nodeId === input.nodeId && t.attempt === input.attempt && t.dispatchToken === input.dispatchToken)) return;
  return { ...input, targets: parsed, stateJson: state_json as string | undefined };
}

function createResultSaveHandler<T>(operation: 'block' | 'dispatch' | 'failed' | 'recovery-dispatch', path: string,
  parse: (params: Record<string, unknown>, body: Record<string, unknown>) => T | undefined,
  write: (input: T) => Promise<ResultSaveBlockOutcome> | 'unsupported',
): RequestHandler {
  const logPath = `/node-executions${path}`;
  return async (req, res) => {
    const body: unknown = req.body;
    const input = body !== null && typeof body === 'object' && !Array.isArray(body)
      ? parse(req.params, body as Record<string, unknown>) : undefined;
    if (!input) {
      apiLog('PUT', logPath, { status: 400 });
      res.status(400).json({ success: false, error: 'Bad Request', message: `Invalid result-save ${operation} request` });
      return;
    }
    try {
      const outcome = await write(input);
      if (operation === 'recovery-dispatch') {
        if (outcome === 'applied' || outcome === 'already_applied') {
          apiLog('PUT', logPath, { status: 200, outcome });
          res.status(200).json({ success: true, data: { outcome, protocol: FENCED_RETRY_PROTOCOL } });
        } else {
          const status = outcome === 'not_found' ? 404 : outcome === 'conflict' ? 409 : 503;
          apiLog('PUT', logPath, { status, outcome });
          res.status(status).json({ success: false });
        }
        return;
      }
      apiLog('PUT', logPath, { status: 200, outcome });
      res.status(200).json(operation === 'dispatch' ? { success: true, data: { outcome } } : { outcome });
    } catch {
      // Do not expose driver errors: they can contain SQL or context bytes.
      const message = `Result-save ${operation} persistence failed`;
      apiLog('PUT', logPath, { status: 500, error: message });
      res.status(500).json({ success: false, error: 'Internal Server Error', message });
    }
  };
}

/** Hosts must mount behind required internal engine authentication and JSON parsing. */
export function createNodeResultSaveBlockHandler(nodeExecRepo: Pick<NodeExecutionRepository, 'blockResultSave'> | null): RequestHandler {
  return createResultSaveHandler('block', NODE_RESULT_SAVE_BLOCK_PATH,
    (params, body) => Object.keys(body).length === 2 ? parseRequest(params, body) : undefined,
    input => nodeExecRepo?.blockResultSave(input) ?? 'unsupported');
}

export function createNodeResultSaveDispatchHandler(nodeExecRepo: Pick<NodeExecutionRepository, 'registerResultSaveDispatch'> | null): RequestHandler {
  return createResultSaveHandler('dispatch', NODE_RESULT_SAVE_DISPATCH_PATH, parseDispatchRequest,
    input => nodeExecRepo?.registerResultSaveDispatch(input) ?? 'unsupported');
}

type RecoveryResultSaveDispatchRepository = Partial<Pick<NodeExecutionRepository, 'registerRecoveryResultSaveDispatch'>>;

/** Advertises the mounted writer only; it does not verify run state or storage readiness. */
export function createNodeRecoveryResultSaveDispatchCapabilityHandler(nodeExecRepo: RecoveryResultSaveDispatchRepository | null): RequestHandler {
  return (req, res) => {
    res.set('Cache-Control', 'private, no-store');
    const identity = parseNodeAttempt(req.params);
    if (!identity) { res.status(400).json({ success: false }); return; }
    if (typeof nodeExecRepo?.registerRecoveryResultSaveDispatch !== 'function') {
      res.status(503).json({ success: false }); return;
    }
    res.json({ success: true, data: { protocol: FENCED_RETRY_PROTOCOL, ...identity } });
  };
}

export function createNodeRecoveryResultSaveDispatchHandler(nodeExecRepo: RecoveryResultSaveDispatchRepository | null): RequestHandler {
  return createResultSaveHandler('recovery-dispatch', NODE_RECOVERY_RESULT_SAVE_DISPATCH_PATH,
    (params, body) => {
      const input = parseDispatchRequest(params, body);
      return input && input.retryEpoch > 0 ? input : undefined;
    }, input => nodeExecRepo?.registerRecoveryResultSaveDispatch?.(input) ?? 'unsupported');
}

export function createNodeResultSaveFailedHandler(nodeExecRepo: Pick<NodeExecutionRepository, 'failResultSave'> | null): RequestHandler {
  return createResultSaveHandler('failed', NODE_RESULT_SAVE_FAILED_PATH, parseFailedRequest,
    input => nodeExecRepo?.failResultSave(input) ?? 'unsupported');
}
