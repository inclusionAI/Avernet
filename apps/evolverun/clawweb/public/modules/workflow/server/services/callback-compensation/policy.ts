import type { HttpCallbackConfigRow } from '../../repositories/http-callback-config-repository.js';
import type { RunSnapshot } from '../../repositories/callback-compensation-source.js';
import type { ReceiverDto, TerminalNotifyEvent } from './types.js';
import { CompensationError } from './types.js';
import { terminalCallback } from './terminal.js';
import { hash } from './protection.js';

export function receiverDto(config: HttpCallbackConfigRow): ReceiverDto {
  let targetOrigin = 'invalid';
  try { targetOrigin = new URL(config.url).origin; } catch { /* Invalid targets remain non-executable. */ }
  return { configId: config.config_id, name: config.name, targetOrigin };
}
export function configHash(config: HttpCallbackConfigRow): string { return hash(config); }
export function configReasons(config: HttpCallbackConfigRow, notifyEvent: TerminalNotifyEvent): string[] {
  const reasons: string[] = [];
  if (config.enabled !== 1) reasons.push('CONFIG_DISABLED');
  try {
    const events = JSON.parse(config.notify_on);
    if (!Array.isArray(events) || !events.includes(notifyEvent)) reasons.push('TERMINAL_EVENT_NOT_SUBSCRIBED');
  } catch { reasons.push('INVALID_SUBSCRIPTION'); }
  try {
    const url = new URL(config.url);
    if (url.protocol !== 'https:' || url.username || url.password || url.hash) reasons.push('UNSAFE_TARGET');
  } catch { reasons.push('UNSAFE_TARGET'); }
  return reasons;
}
// run.env is a caller-supplied purpose label, not deployment provenance or authorization.
// Keep the deployment argument for callers; service ownership enforces that scope separately.
export function runReasons(snapshot: RunSnapshot, _environment: string, completedAt: number | null): string[] {
  const { run, nodes } = snapshot;
  const reasons: string[] = [];
  const callback = terminalCallback(run.status);
  if (!callback) reasons.push('NOT_TERMINAL');
  if (snapshot.trial) reasons.push('TRIAL_RUN');
  if (completedAt === null || !Number.isFinite(completedAt)) reasons.push('COMPLETION_TIME_MISSING');
  if (!Number.isSafeInteger(run.retry_epoch) || run.retry_epoch < 0) reasons.push('RETRY_EPOCH_UNVERIFIED');
  if (nodes.some(n => n.workflow_id !== run.workflow_id || n.flow_id !== run.flow_id)) reasons.push('NODE_OWNERSHIP_MISMATCH');
  for (const field of ['result_json', 'params_json', 'input_json']) {
    const value = run[field];
    // Error/cancellation results may be absent or plain text; preserve them verbatim.
    if (field === 'result_json' && callback && callback.status !== 'succeeded') {
      if (value !== null && typeof value !== 'string') reasons.push('INVALID_RUN_JSON');
      continue;
    }
    if (field === 'result_json' && value === null) reasons.push('RESULT_MISSING');
    if (value !== null) {
      try { if (typeof value !== 'string') throw new Error('Not JSON text'); JSON.parse(value); }
      catch { reasons.push('INVALID_RUN_JSON'); }
    }
  }
  try {
    const state = run.state_json ? JSON.parse(run.state_json) : null;
    if (state && typeof state === 'object' && !Array.isArray(state) && state.flowId !== undefined && state.flowId !== run.flow_id) reasons.push('STATE_IDENTITY_MISMATCH');
    if (state && (typeof state !== 'object' || Array.isArray(state))) reasons.push('INVALID_STATE_JSON');
    if (state && (Object.hasOwn(state, 'fanoutOrigin') || Object.hasOwn(state, 'fanoutMap')
      || Object.hasOwn(state, '_fanout') || Object.hasOwn(state, 'subworkflowFanouts'))) reasons.push('FANOUT_REQUIRES_REVIEW');
  } catch { reasons.push('INVALID_STATE_JSON'); }
  return reasons;
}
/** Explicit callback projection; raw JSON strings remain byte-for-byte strings, no credentials. */
export function buildPayload(snapshot: RunSnapshot, includeOutput: boolean): unknown {
  const { env, retry_epoch, state_json, ...run } = snapshot.run;
  const callback = terminalCallback(run.status);
  if (!callback) throw new CompensationError('NOT_TERMINAL', 409);
  const nodes = snapshot.nodes.map(({ output_json, ...node }) => includeOutput ? { ...node, output_json } : node);
  return { workflow_id: run.workflow_id, flow_id: run.flow_id, status: callback.status,
    ext_info: { flow_runs: { ...run, credentials_json: null }, node_executions: nodes } };
}
/** Preview only structural information. Never display sensitive values, arbitrary keys or raw text. */
function shape(value: unknown, depth = 0): unknown {
  if (value === null) return null;
  if (depth > 4) return '[redacted]';
  if (typeof value === 'string') {
    try { return { type: 'json-string', structure: shape(JSON.parse(value), depth + 1) }; }
    catch { return '[redacted]'; }
  }
  if (Array.isArray(value)) return { type: 'array', length: value.length, elements: value.slice(0, 3).map(v => shape(v, depth + 1)) };
  if (typeof value === 'object') return { type: 'object', fieldCount: Object.keys(value).length,
    values: Object.values(value).slice(0, 10).map(v => shape(v, depth + 1)) };
  return `[${typeof value}]`;
}
export function redactedPayload(snapshot: RunSnapshot, includeOutput: boolean): unknown {
  return { workflow_id: snapshot.run.workflow_id, flow_id: snapshot.run.flow_id, status: terminalCallback(snapshot.run.status)?.status ?? snapshot.run.status,
    ext_info: { flow_runs: { status: snapshot.run.status, current_phase: snapshot.run.current_phase == null ? null : '[redacted]',
      result_json: shape(snapshot.run.result_json), params_json: shape(snapshot.run.params_json),
      input_json: shape(snapshot.run.input_json), credentials_json: null },
    node_executions: snapshot.nodes.map(() => ({ input_json: '[redacted]', ...(includeOutput ? { output_json: '[redacted]' } : {}) })) } };
}
