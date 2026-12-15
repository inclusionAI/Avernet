import { SessionRecoveryError } from './errors.js';

export const SESSION_RECOVERY_QUOTA_KEY = 'session_recovery_quota';
export type RecoveryQuotaPool = 'high' | 'normal' | 'repair';
export type RecoveryQuotaLimits = { bot: number; total: number };
export type RecoveryAdmissionConfiguration = { max_waiting: number; wait_timeout_ms: number };
export type RecoveryQuotaConfiguration = Record<'normal' | 'high', RecoveryQuotaLimits> & { admission: RecoveryAdmissionConfiguration };
export type RecoveryQuotaCounts = { pool: string | null; pool_used: number | string; bot_used: number | string };

export function invalidQuotaConfiguration(): never {
  throw new SessionRecoveryError(503, 'recovery_quota_configuration_invalid', '自愈容量配置无效');
}

export function parseRecoveryQuota(raw: string): RecoveryQuotaConfiguration {
  let value: unknown;
  try { value = JSON.parse(raw); } catch { return invalidQuotaConfiguration(); }
  const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
  if (!object(value) || Object.keys(value).some(key => !['high', 'normal', 'admission'].includes(key))) return invalidQuotaConfiguration();
  for (const pool of ['high', 'normal']) {
    const limits = value[pool];
    if (!object(limits) || Object.keys(limits).some(key => !['bot', 'total'].includes(key))
      || !Number.isSafeInteger(limits.bot) || Number(limits.bot) < 0
      || !Number.isSafeInteger(limits.total) || Number(limits.total) < 0) return invalidQuotaConfiguration();
  }
  const admission = value.admission;
  if (!object(admission) || Object.keys(admission).some(key => !['max_waiting', 'wait_timeout_ms'].includes(key))
    || !Number.isSafeInteger(admission.max_waiting) || Number(admission.max_waiting) < 0
    || !Number.isSafeInteger(admission.wait_timeout_ms) || Number(admission.wait_timeout_ms) <= 0
    || Number(admission.wait_timeout_ms) > 2_147_483_647) return invalidQuotaConfiguration();
  return value as RecoveryQuotaConfiguration;
}

export function recoveryQuotaUsage(rows: RecoveryQuotaCounts[], pool: RecoveryQuotaPool) {
  let botUsed = 0, poolUsed = 0;
  for (const row of rows) {
    if (!['high', 'normal', 'repair'].includes(row.pool ?? ''))
      throw new SessionRecoveryError(503, 'recovery_quota_pool_unclassified', '未结束任务的分池归属无效，暂不接收新任务');
    const bots = Number(row.bot_used), total = Number(row.pool_used);
    if (![bots, total].every(value => Number.isSafeInteger(value) && value >= 0)) return invalidQuotaConfiguration();
    // Normal/high still share their per-Bot counter. Repair has an independent budget.
    if ((pool === 'repair') !== (row.pool === 'repair')) continue;
    botUsed += bots;
    if (row.pool === pool) poolUsed += total;
  }
  return { botUsed, poolUsed };
}

export type RecoveryAdmissionReason = 'bot_full' | 'pool_full' | 'queue_full' | 'queue_timeout';
export class RecoveryAdmissionError extends SessionRecoveryError {
  constructor(readonly reason: RecoveryAdmissionReason, readonly queueWaitMs = 0) {
    const busy = reason === 'queue_full' || reason === 'queue_timeout';
    const messages = { bot_full: '此 Bot 的未结束自愈任务已达上限，未创建新任务',
      pool_full: '所属池的未结束自愈任务已达上限，未创建新任务',
      queue_full: '本进程创建等待队列已满，任务尚未受理', queue_timeout: '创建请求排队超时，任务尚未受理' };
    super(busy ? 503 : 429, busy ? 'recovery_quota_busy' : 'recovery_quota_exceeded', messages[reason]);
  }
}
