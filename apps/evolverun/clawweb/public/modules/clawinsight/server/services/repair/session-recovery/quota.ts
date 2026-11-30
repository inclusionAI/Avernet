import { SessionRecoveryError } from './errors.js';

export const SESSION_RECOVERY_QUOTA_KEY = 'session_recovery_quota';
export type RecoveryQuotaPool = 'high' | 'normal';
export type RecoveryQuotaLimits = { bot: number; total: number };
export type RecoveryQuotaConfiguration = Record<RecoveryQuotaPool, RecoveryQuotaLimits>;
export type RecoveryQuotaCounts = { pool: string | null; pool_used: number | string; bot_used: number | string };

export function invalidQuotaConfiguration(): never {
  throw new SessionRecoveryError(503, 'recovery_quota_configuration_invalid', '自愈容量配置无效');
}

export function parseRecoveryQuota(raw: string): RecoveryQuotaConfiguration {
  let value: unknown;
  try { value = JSON.parse(raw); } catch { return invalidQuotaConfiguration(); }
  const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
  if (!object(value) || Object.keys(value).some(key => !['high', 'normal'].includes(key))) return invalidQuotaConfiguration();
  for (const pool of ['high', 'normal']) {
    const limits = value[pool];
    if (!object(limits) || Object.keys(limits).some(key => !['bot', 'total'].includes(key))
      || !Number.isSafeInteger(limits.bot) || Number(limits.bot) < 0
      || !Number.isSafeInteger(limits.total) || Number(limits.total) < 0) return invalidQuotaConfiguration();
  }
  return value as RecoveryQuotaConfiguration;
}

export function recoveryQuotaUsage(rows: RecoveryQuotaCounts[], pool: RecoveryQuotaPool) {
  let botUsed = 0, poolUsed = 0;
  for (const row of rows) {
    if (!['high', 'normal'].includes(row.pool ?? ''))
      throw new SessionRecoveryError(503, 'recovery_quota_pool_unclassified', '仍有未结束任务尚未分池，暂不接收新任务');
    const bots = Number(row.bot_used), total = Number(row.pool_used);
    if (![bots, total].every(value => Number.isSafeInteger(value) && value >= 0)) return invalidQuotaConfiguration();
    botUsed += bots;
    if (row.pool === pool) poolUsed = total;
  }
  return { botUsed, poolUsed };
}
