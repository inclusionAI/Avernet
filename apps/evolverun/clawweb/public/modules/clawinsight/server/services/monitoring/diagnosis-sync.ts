import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { DistributedLockRepository } from '@avernet/clawweb-shared/server/repositories/distributed-lock-repository';
import { DistributedLockService, type DistributedLease } from '@avernet/clawweb-shared/server/services/distributed-lock';
import { AppConfigRepository } from '@avernet/clawevolve/server/repositories/app-config-repository';
import { BotDiagnosisRecoveryConfigRepository } from '../../repositories/bot-diagnosis-recovery-config-repository.js';
import { diagnosisTeams } from '../repair/session-recovery/bot-configuration.js';
import { legacyAllowedTargets } from '../repair/session-recovery/legacy-configuration.js';
import { MonitoringError, type MonitoringTarget } from './contracts.js';
import { validBotConfiguration, type BotDiagnosisRecoveryConfig } from './bot-config-contracts.js';
import { initialDiagnosisConfig, supportsDiagnosis, withDiagnosisMetadata } from './diagnosis-policy.js';
import { targetKey } from './target.js';

type Source = MonitoringTarget & { ownerId: string; status: string; deleted: number; engine: string; kind: string };
type Stats = { scanned: number; changed: number; skipped: number; invalid: number; protected: number; missing: number };
const columns = 'bot_id AS botId, entity_id AS entityId, env';

async function policies(db: IDatabase) {
  const app = new AppConfigRepository(db);
  const legacy = await legacyAllowedTargets(app).catch(() => {
    console.warn('[diagnosis-scope] legacy policy unavailable, new enrollments paused');
    return null;
  });
  return { legacy, teams: await diagnosisTeams(app) };
}

type Policies = Awaited<ReturnType<typeof policies>>;
async function nextConfig(row: Source, old: BotDiagnosisRecoveryConfig | null, policy: Policies, stats: Stats) {
  if (row.deleted === 1 || row.status === 'RECYCLED' || row.status === 'RELEASED') {
    if (!old) return;
    // Recycling can be reversed. Only confirmed deletion clears the owner's recovery choice.
    return { diagnosisEnabled: false, recoveryEnabled: row.deleted === 1 ? false : old.recoveryEnabled,
      configJson: old.configJson };
  }
  if (row.deleted !== 0 || !row.engine || !row.kind) { stats.invalid++; return; }
  // Unsupported combinations retire even when TC reports FAILED or a transitional state.
  const obj = old && validBotConfiguration(old.configJson) ? JSON.parse(old.configJson) : null;
  const supported = supportsDiagnosis(row.engine, row.kind, obj?.diagnosis_user_input_contains);
  const transitional = supported && row.status !== 'ACTIVE';
  if (transitional && !old) { stats.skipped++; return; }
  if (!old) {
    if (!supported) return;
    if (!policy.legacy || policy.legacy.has(targetKey(row))) { stats.protected++; return; }
    // An explicit default would suppress a legacy handbook assignment.
    try { if (policy.teams.inherited(row)) { stats.protected++; return; } }
    catch { stats.invalid++; return; }
    return { diagnosisEnabled: true, recoveryEnabled: false,
      configJson: JSON.stringify(initialDiagnosisConfig(row.engine, row.kind)) };
  }
  const switches = { diagnosisEnabled: transitional ? old.diagnosisEnabled : supported, recoveryEnabled: old.recoveryEnabled };
  const invalid = () => {
    stats.invalid++;
    // Malformed metadata must not prevent removal or enable an unpublishable row.
    return supported ? undefined : { ...switches, configJson: old.configJson };
  };
  if (!obj) return invalid();
  let team;
  try { team = await policy.teams.resolve(row, obj.team_key); }
  catch {
    const key = obj.team_key ?? obj.diagnosis_team_key;
    if (typeof key !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(key) || typeof obj.high_protection !== 'boolean') return invalid();
    stats.invalid++;
    team = { key, high: obj.high_protection };
  }
  const configJson = withDiagnosisMetadata(old.configJson, row.engine, row.kind, team);
  if (Buffer.byteLength(configJson) > 8192) return invalid();
  return { ...switches, configJson };
}

async function applyBatch(tx: IDatabase, rows: Source[], policy: Policies, stats: Stats, lease: DistributedLease) {
  const repo = new BotDiagnosisRecoveryConfigRepository(tx);
  const current = await repo.findMany(rows);
  for (const [i, row] of rows.entries()) {
    const old = current[i];
    const next = await nextConfig(row, old, policy, stats);
    if (!next) continue;
    const { configJson, diagnosisEnabled, recoveryEnabled } = next;
    const write = { diagnosisEnabled, recoveryEnabled, expectedVersion: old?.version ?? 0, updatedBy: 'diagnosis-scope' };
    lease.assertHeld();
    if (configJson !== old?.configJson) {
      await repo.replaceConfiguration(row, { ...write, configJson }); stats.changed++;
    } else if (diagnosisEnabled !== old.diagnosisEnabled || recoveryEnabled !== old.recoveryEnabled) {
      await repo.setSwitches(row, write); stats.changed++;
    }
  }
  lease.assertHeld();
}

async function run(db: IDatabase, lease: DistributedLease) {
  const rows = await db.query<Source>(`SELECT ${columns}, owner_id AS ownerId, active_engine AS engine, bot_type AS kind,
    status, is_delete AS deleted FROM ac_bots WHERE avernet_tenant=?`, ['teamclaw']);
  lease.assertHeld();
  const stats: Stats = { scanned: rows.length, changed: 0, skipped: 0, invalid: 0, protected: 0, missing: 0 };
  const sources = new Map<string, Source | null>();
  for (const row of rows) {
    if (row.env !== 'prod') continue;
    if (!row.botId || !row.entityId) { stats.invalid++; continue; }
    const key = targetKey(row);
    if (sources.has(key)) { sources.set(key, null); stats.invalid++; }
    else sources.set(key, row);
  }
  // A missing identity could be a partial scan or reassignment. Never infer a deletion from absence.
  const enabled = await db.query<MonitoringTarget>(`SELECT ${columns} FROM ce_bot_diagnosis_recovery_config
    WHERE env=? AND (diagnosis_enabled=1 OR recovery_enabled=1)`, ['prod']);
  stats.missing = enabled.filter(t => !sources.has(targetKey(t))).length;
  const changes = [...sources.values()].filter((row): row is Source => row !== null);
  const policy = await policies(db);
  for (let i = 0; i < changes.length; i += 100) {
    const batch = changes.slice(i, i + 100);
    for (let attempt = 0; ; attempt++) {
      lease.assertHeld();
      const pending = { ...stats };
      try {
        await db.transaction(tx => applyBatch(tx, batch, policy, pending, lease));
        Object.assign(stats, pending); break;
      } catch (error) {
        if (!(error instanceof MonitoringError && error.code === 'EVENT_CONFLICT' && attempt < 3)) throw error;
      }
    }
  }
  return stats;
}

type HostEnvironment = 'pre' | 'prod';

export async function reconcileDiagnosisScope(db: IDatabase, hostEnv: HostEnvironment) {
  // Check before claiming the lease so disabled polls never consume the hourly window.
  const row = await new AppConfigRepository(db).findByKey('diagnosis_scope_runtime');
  const config = row?.enabled === 1 ? JSON.parse(row.config_json) : null;
  if (config?.enabled !== true) return { acquired: false } as const;
  const { execution_env: executionEnv = 'pre' } = config;
  if (executionEnv !== hostEnv) return { acquired: false } as const;

  // The lease belongs to the production roster. Changing the executor must preserve its cooldown.
  return new DistributedLockService(new DistributedLockRepository(db)).withLease({
    environment: 'prod', scene: 'diagnosis-scope', tenantId: 'teamclaw', resourceKey: 'hourly',
    leaseMs: 60000, renewEveryMs: 15000, minIntervalMs: 3600000,
  }, lease => run(db, lease));
}

const started = new WeakSet<IDatabase>();
export function startDiagnosisSync(db: IDatabase, hostEnv: HostEnvironment) {
  if (started.has(db)) return;
  started.add(db);
  const tick = async () => {
    const begin = performance.now();
    try {
      const result = await reconcileDiagnosisScope(db, hostEnv);
      if (result.acquired) {
        const stats = { hostEnv, ...result.value, elapsedMs: Math.round(performance.now() - begin) };
        if (stats.invalid || stats.missing || stats.protected) console.warn('[diagnosis-scope] targets require review', stats);
        else console.info('[diagnosis-scope] hourly', stats);
      }
    } catch (error) {
      console.error('[diagnosis-scope] hourly reconciliation failed', { hostEnv, reason: error instanceof Error ? error.name : 'unknown' });
    }
    setTimeout(tick, 60000).unref();
  };
  void tick();
}
