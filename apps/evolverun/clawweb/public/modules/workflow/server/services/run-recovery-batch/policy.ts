import { RecoveryBatchError, type RecoveryBatch, type RecoveryItem, type RecoveryPreviewScope, type RecoveryStoredBatch } from './types.js';

export const MAX_RECOVERY_ITEMS = 200;
export const PREVIEW_TTL_MS = 10 * 60_000;
export const OBSERVATION_TIMEOUT_MS = 4 * 60 * 60_000;
export const DISPATCH_TIMEOUT_MS = 90_000;
const MAX_RANGE_MS = 31 * 24 * 60 * 60_000;

export function positiveEpoch(value: unknown): number | null {
  const n = typeof value === 'string' && /^(?:0|[1-9]\d*)$/.test(value) ? Number(value) : value;
  return typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 ? n : null;
}

export function parseRecoveryScope(input: unknown): RecoveryPreviewScope {
  const fail = () => new RecoveryBatchError(400, 'INVALID_RECOVERY_SCOPE', '请选择有效的失败时间范围（最多 31 天）和轮次设置。');
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw fail();
  const p = input as Record<string, unknown>;
  if (Object.keys(p).some(k => !['mode', 'from', 'to', 'maxRounds', 'intervalSeconds', 'executionScope'].includes(k))
    || (Object.prototype.hasOwnProperty.call(p, 'executionScope') && p.executionScope !== 'range')) throw fail();
  const time = (value: unknown): number => {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{3})?Z$/.test(value)) throw fail();
    const millis = Date.parse(value);
    if (!Number.isFinite(millis) || new Date(millis).toISOString() !== (value.length === 20 ? value.replace('Z', '.000Z') : value)) throw fail();
    return millis;
  };
  const from = time(p.from), to = time(p.to);
  if (from >= to || to - from > MAX_RANGE_MS || (p.mode !== 'rerun' && p.mode !== 'retry')
    || (p.maxRounds !== 1 && p.maxRounds !== 2 && p.maxRounds !== 3)
    || (p.intervalSeconds !== 60 && p.intervalSeconds !== 300 && p.intervalSeconds !== 600)) throw fail();
  return { mode: p.mode, from: new Date(from).toISOString(), to: new Date(to).toISOString(), maxRounds: p.maxRounds, intervalSeconds: p.intervalSeconds,
    ...(p.executionScope === 'range' && { executionScope: p.executionScope }) };
}

export function publicItem(item: RecoveryItem): RecoveryItem {
  const { flowId, completedAt, nodeId, status, detail, round, newFlowId } = item;
  return { flowId, completedAt, nodeId, status, detail, round, newFlowId };
}

export function publicBatch(batch: RecoveryStoredBatch): RecoveryBatch {
  const { batchId, mode, from, to, maxRounds, intervalSeconds, currentRound, status, stopRequested, nextRoundAt, items, range } = batch;
  return { batchId, mode, from, to, maxRounds, intervalSeconds, currentRound, status, stopRequested, nextRoundAt, items: items.map(publicItem),
    ...(range && { range: { page: range.page, hasMore: range.beforeId !== null,
      previous: { scanned: range.previous.scanned, succeeded: range.previous.succeeded, failed: range.previous.failed,
        skipped: range.previous.skipped, unknown: range.previous.unknown,
        ...(range.previous.sent !== undefined && { sent: range.previous.sent }) } } }) };
}
