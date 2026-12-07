import type { RecoveryScheduleRouting } from '../../services/repair/session-recovery/schedule.js';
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
export async function readRecoveryQuotaUsage(db: IDatabase, target: Target, pool: RecoveryQuotaPool, route?: RecoveryScheduleRouting) {
  const extract = (path: string) => db.dbType === 'sqlite'
    ? `JSON_EXTRACT(config_json, '${path}')` : `JSON_UNQUOTE(JSON_EXTRACT(config_json, '${path}'))`;
  const exact = (expression: string) => db.dbType === 'sqlite'
    ? `(${expression}) COLLATE BINARY` : `CONVERT(${expression} USING utf8mb4) COLLATE utf8mb4_bin`;
  const frozenPool = db.dbType === 'sqlite' ? extract('$.quotaPool')
    : `CASE WHEN JSON_TYPE(JSON_EXTRACT(config_json, '$.quotaPool')) = 'NULL' THEN NULL ELSE ${extract('$.quotaPool')} END`;
  const routeParams: unknown[] = [];
  const match = (owner: string, bot: string, env: string) => {
    if (route?.all) return '1 = 1';
    if (!route?.bots.length) return '1 = 0';
    return '(' + route.bots.map(target => {
      routeParams.push(target.entity_id, target.bot_id, target.env);
      return `(${exact(owner)} = ? AND ${exact(bot)} = ? AND ${exact(env)} = ?)`;
    }).join(' OR ') + ')';
  };
  const sources: string[] = [];
  if (!route?.all) sources.push(`SELECT user_id, bot_id, ${frozenPool} AS pool, ${extract('$.request.target.env')} AS target_env
    FROM ce_tasks WHERE task_type = 'session_recovery' AND status IN ('pending','running','waiting_owner','waiting_effect')
    ${route?.bots.length ? `AND NOT ${match('user_id', 'bot_id', extract('$.request.target.env'))}` : ''}`);
  if (route?.all || route?.bots.length) {
    const selected = match('owner_id', 'bot_id', 'target_env');
    // Disjoint index ranges: requested pool, this Bot in the other pool, and unclassified legacy pools.
    sources.push(`SELECT owner_id AS user_id, bot_id, quota_pool AS pool, target_env
      FROM insight_session_recovery_schedule WHERE capacity_state IN ('held','releasing')
      AND ${selected} AND quota_pool = ?`);
    routeParams.push(pool);
    const other = pool === 'normal' ? 'high' : 'normal';
    const selectedBot = match('owner_id', 'bot_id', 'target_env');
    sources.push(`SELECT owner_id AS user_id, bot_id, quota_pool AS pool, target_env
      FROM insight_session_recovery_schedule WHERE capacity_state IN ('held','releasing') AND ${selectedBot}
      AND quota_pool = ? AND owner_id = ? AND bot_id = ? AND target_env = ?`);
    routeParams.push(other, target.entity_id, target.bot_id, target.env);
    const legacyTargets = match('owner_id', 'bot_id', 'target_env');
    sources.push(`SELECT owner_id AS user_id, bot_id, quota_pool AS pool, target_env
      FROM insight_session_recovery_schedule WHERE capacity_state IN ('held','releasing') AND ${legacyTargets}
      AND (quota_pool IS NULL OR quota_pool NOT IN ('normal','high'))`);
  }
  // One statement snapshot: each target is counted by exactly one source, across both control planes.
  const rows = await db.query<Group>(`SELECT pool,
    ${exact('CASE WHEN pool IS NULL THEN user_id END')} AS legacy_owner,
    ${exact('CASE WHEN pool IS NULL THEN bot_id END')} AS legacy_bot,
    ${exact('CASE WHEN pool IS NULL THEN target_env END')} AS legacy_env,
    COUNT(*) AS pool_used,
    SUM(CASE WHEN ${exact('user_id')} = ? AND ${exact('bot_id')} = ? AND ${exact('target_env')} = ? THEN 1 ELSE 0 END) AS bot_used
    FROM (${sources.join(' UNION ALL ')}) AS unfinished
    GROUP BY pool, legacy_owner, legacy_bot, legacy_env`, [target.entity_id, target.bot_id, target.env, ...routeParams]);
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

/** Legacy tasks keep the existing current Bot/team classification until their pool has been frozen. */
export async function resolveLegacyRecoveryPool(db: IDatabase, target: Target): Promise<RecoveryQuotaPool> {
  const configs = await new BotDiagnosisRecoveryConfigRepository(db).findManyForOwners([
    { botId: target.bot_id, ownerId: target.entity_id, env: target.env },
  ]);
  return recoveryQuotaPoolForConfiguration(target, configs[0], new AppConfigRepository(db));
}
