import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { AppConfigRepository } from '@avernet/clawevolve/server/repositories/app-config-repository';
import { BotDiagnosisRecoveryConfigRepository } from '../bot-diagnosis-recovery-config-repository.js';
import { recoveryQuotaPoolForConfiguration } from '../../services/repair/session-recovery/bot-configuration.js';
import { recoveryQuotaUsage, type RecoveryQuotaCounts, type RecoveryQuotaPool } from '../../services/repair/session-recovery/quota.js';
import { SessionRecoveryError } from '../../services/repair/session-recovery/errors.js';
import type { RecoveryRequest } from '../../services/repair/session-recovery/contracts.js';

type Group = RecoveryQuotaCounts & { legacy_owner: string | null; legacy_bot: string | null; legacy_env: string | null };
type Target = Pick<RecoveryRequest['target'], 'bot_id' | 'entity_id' | 'env'>;

/** One primary aggregate; only missing pools add batched current Bot/team reads. Never hydrate or update Tasks. */
export async function readRecoveryQuotaUsage(db: IDatabase, target: Target, pool: RecoveryQuotaPool) {
  const extract = (path: string) => db.dbType === 'sqlite'
    ? `JSON_EXTRACT(config_json, '${path}')` : `JSON_UNQUOTE(JSON_EXTRACT(config_json, '${path}'))`;
  const exact = (expression: string) => db.dbType === 'sqlite'
    ? `(${expression}) COLLATE BINARY` : `CONVERT(${expression} USING utf8mb4) COLLATE utf8mb4_bin`;
  const frozenPool = db.dbType === 'sqlite' ? extract('$.quotaPool')
    : `CASE WHEN JSON_TYPE(JSON_EXTRACT(config_json, '$.quotaPool')) = 'NULL' THEN NULL ELSE ${extract('$.quotaPool')} END`;
  const rows = await db.query<Group>(`SELECT pool,
    ${exact('CASE WHEN pool IS NULL THEN user_id END')} AS legacy_owner,
    ${exact('CASE WHEN pool IS NULL THEN bot_id END')} AS legacy_bot,
    ${exact('CASE WHEN pool IS NULL THEN target_env END')} AS legacy_env,
    COUNT(*) AS pool_used,
    SUM(CASE WHEN ${exact('user_id')} = ? AND ${exact('bot_id')} = ? AND ${exact('target_env')} = ? THEN 1 ELSE 0 END) AS bot_used
    FROM (SELECT user_id, bot_id, ${frozenPool} AS pool, ${extract('$.request.target.env')} AS target_env
      FROM ce_tasks WHERE task_type = 'session_recovery'
      AND status IN ('pending','running','waiting_owner','waiting_effect')) AS unfinished
    GROUP BY pool, legacy_owner, legacy_bot, legacy_env`, [target.entity_id, target.bot_id, target.env]);
  const legacy = rows.filter(row => row.pool == null);
  if (rows.some(row => row.pool != null && !['normal', 'high'].includes(row.pool))) return recoveryQuotaUsage(rows, pool);
  if (!legacy.length) return recoveryQuotaUsage(rows, pool);
  const targets = legacy.map((row): Target => {
    if (!row.legacy_owner || !row.legacy_bot || (row.legacy_env !== 'pre' && row.legacy_env !== 'prod'))
      throw new SessionRecoveryError(503, 'recovery_quota_pool_unclassified', '旧任务缺少 Bot 身份，无法解析分池归属');
    return { entity_id: row.legacy_owner, bot_id: row.legacy_bot, env: row.legacy_env };
  });
  const configs = await new BotDiagnosisRecoveryConfigRepository(db).findManyForOwners(
    targets.map(t => ({ botId: t.bot_id, ownerId: t.entity_id, env: t.env })));
  const app = new AppConfigRepository(db), cache = new Map<string, ReturnType<AppConfigRepository['findByKey']>>();
  const policies = { findByKey: (key: string) => {
    if (!cache.has(key)) cache.set(key, app.findByKey(key));
    return cache.get(key)!;
  } };
  const pools = await Promise.all(targets.map((t, i) => recoveryQuotaPoolForConfiguration(t, configs[i], policies)));
  let index = 0;
  return recoveryQuotaUsage(rows.map(row => row.pool == null ? { ...row, pool: pools[index++] } : row), pool);
}
