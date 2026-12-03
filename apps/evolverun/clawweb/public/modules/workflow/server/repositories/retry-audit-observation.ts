import { Buffer } from 'node:buffer';
import { AuditedRetryError, isAuditedRetryFlowId } from '../contracts/audited-retry.js';
import type { AuthorizedRetryAuditProducer } from '../contracts/retry-audit-ingestion.js';
import { retryAuditEventId } from './retry-audit-repository.js';

const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const scopeId = /^[A-Za-z0-9_.:/-]{1,190}$/;
const id = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$/;
const digest = /^[a-f0-9]{64}$/;
const errorCodes = new Set(['pack_unavailable', 'pack_incompatible', 'checkpoint_invalid', 'native_cas_conflict', 'prepare_unavailable']);
const eventKeys = ['schemaVersion', 'flowId', 'retryId', 'producerId', 'producerSeq', 'eventId', 'eventType', 'logicalId', 'retryEpoch', 'occurredAtMs', 'details'];
const matches = (pattern: RegExp, value: unknown): value is string => typeof value === 'string' && pattern.test(value);
const jsonObject = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object'
  && [Object.prototype, null].includes(Object.getPrototypeOf(value));
const int = (value: unknown, min = 0, max = Number.MAX_SAFE_INTEGER): value is number => typeof value === 'number'
  && Number.isSafeInteger(value) && value >= min && value <= max;
const invalid = (): never => { throw new AuditedRetryError('invalid_request'); };

export function validateRetryAuditProducer(input: AuthorizedRetryAuditProducer): void {
  if (!isAuditedRetryFlowId(input.flowId) || !matches(uuid, input.retryId)
    || !matches(uuid, input.producerId) || !matches(scopeId, input.engineId)) invalid();
}

function validateDetail(key: string, value: unknown, failed: boolean): boolean {
  switch (key) {
    case 'source': return value === 'bot_command' || value === 'mailbox' || value === 'recovery';
    case 'nodeId': return matches(id, value);
    case 'workflowDigest': case 'checkpointDigest': return matches(digest, value);
    case 'previousEpoch': return int(value, 0, 2_147_483_647);
    case 'admissionAttempt': return int(value, 1);
    case 'durationMs': return int(value);
    case 'errorCode': return failed && typeof value === 'string' && errorCodes.has(value);
    case 'failureStage': return failed && value === 'prepare';
    default: return false;
  }
}

/** Validate even non-HTTP callers. Hash exact canonical occurrence data, not
 * the transport JSON's key order or the time of a replay. */
export function parseRetryAuditObservation(input: AuthorizedRetryAuditProducer, raw: unknown) {
  if (!jsonObject(raw) || Object.keys(raw).length !== eventKeys.length || !eventKeys.every(key => Object.hasOwn(raw, key))) return invalid();
  const { schemaVersion, flowId, retryId, producerId, producerSeq, eventId, eventType, logicalId, retryEpoch, occurredAtMs, details } = raw;
  if (schemaVersion !== 1 || flowId !== input.flowId || retryId !== input.retryId || producerId !== input.producerId
    || !int(producerSeq, 1) || !matches(digest, eventId) || !matches(id, logicalId) || retryEpoch !== null || !int(occurredAtMs)
    || (eventType !== 'retry_prepared' && eventType !== 'retry_preparation_failed') || !jsonObject(details)) return invalid();
  const failed = eventType === 'retry_preparation_failed';
  if ((failed && !Object.hasOwn(details, 'errorCode')) || Object.entries(details).some(([key, value]) => !validateDetail(key, value, failed))) return invalid();
  if (eventId !== retryAuditEventId({ flowId, retryId, eventType, logicalId })) return invalid();
  const body = { flowId, retryId, eventType, logicalId, retryEpoch: null, occurredAtMs,
    details: Object.fromEntries(Object.keys(details).sort().map(key => [key, details[key]])) };
  if (Buffer.byteLength(JSON.stringify(body), 'utf8') > 1_536) return invalid();
  return { ...body, schemaVersion, producerId, producerSeq, eventId };
}
