import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { DistributedLockRepository } from '@avernet/clawweb-shared/server/repositories/distributed-lock-repository';
import { DistributedLockService, type DistributedLease } from '@avernet/clawweb-shared/server/services/distributed-lock';
import { AppConfigRepository } from '@avernet/clawevolve/server/repositories/app-config-repository';
import { BotDiagnosisRecoveryConfigRepository } from '../../repositories/bot-diagnosis-recovery-config-repository.js';
import { SESSION_RECOVERY_TEAMS_KEY, validateRecoveryTeamConfiguration } from '../repair/session-recovery/bot-configuration.js';
import { legacyAllowedTargets } from '../repair/session-recovery/legacy-configuration.js';
import { MonitoringError, type MonitoringTarget } from './contracts.js';
import { validBotConfiguration, type BotDiagnosisRecoveryConfig } from './bot-config-contracts.js';
import { initialDiagnosisConfig, supportsDiagnosis } from './diagnosis-policy.js';
import { targetKey } from './target.js';

type Source = MonitoringTarget & { status: string; deleted: number; engine: string; kind: string };
type Stats = { scanned: number; changed: number; skipped: number; invalid: number; protected: number; missing: number };
const columns = 'bot_id AS botId, entity_id AS entityId, env';

async function policies(db: IDatabase) {
  const app = new AppConfigRepository(db);
  const legacy = await legacyAllowedTargets(app).catch(() => {
    console.warn('[diagnosis-scope] legacy policy unavailable, new enrollments paused');
    return null;
  });
  const row = await app.findByKey(SESSION_RECOVERY_TEAMS_KEY).catch(() => null);
  const teams = new Map<string, boolean>();
  if (row?.enabled === 1) {
    let values;
    try { values = JSON.parse(row.config_json)?.teams; } catch { values = null; }
    for (const key of Object.keys(values ?? {})) {
      if (!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(key)) continue;
      try {
        const high = await validateRecoveryTeamConfiguration(JSON.stringify({ team_key: key }), { findByKey: async () => row });
        teams.set(key, high);
      } catch { /* Invalid team is counted on each affected target. */ }
    }
  }
  return { legacy, teams };
}

type Policies = Awaited<ReturnType<typeof policies>>;
function nextConfig(row: Source, old: BotDiagnosisRecoveryConfig | null, policy: Policies, stats: Stats) {
  if (row.deleted === 1 || row.status === 'RECYCLED' || row.status === 'RELEASED') {
    if (!old) return;
    return { diagnosisEnabled: false, recoveryEnabled: false, configJson: old.configJson };
  }
  if (row.deleted !== 0 || !row.engine || !row.kind) { stats.invalid++; return; }
  // Unsupported combinations retire even when TC reports FAILED or a transitional state.
  const supported = supportsDiagnosis(row.engine, row.kind);
  if (supported && row.status !== 'ACTIVE') { stats.skipped++; return; }
  if (!old) {
    if (!supported) return;
    if (!policy.legacy || policy.legacy.has(targetKey(row))) { stats.protected++; return; }
    return { diagnosisEnabled: true, recoveryEnabled: false,
      configJson: JSON.stringify(initialDiagnosisConfig(row.engine, row.kind)) };
  }
  // A previous stop already cleared recovery. Preserve deliberate recovery changes on active Bots.
  const switches = { diagnosisEnabled: supported, recoveryEnabled: old.recoveryEnabled };
  const invalid = () => {
    stats.invalid++;
    // Malformed metadata must not prevent removal or enable an unpublishable row.
    return supported ? undefined : { ...switches, configJson: old.configJson };
  };
  if (!validBotConfiguration(old.configJson)) return invalid();
  const obj = JSON.parse(old.configJson);
  const high = policy.teams.get(obj.team_key);
  if (high === undefined) {
    if (!obj.team_key || typeof obj.high_protection !== 'boolean') return invalid();
    stats.invalid++;
  }
  let configJson = old.configJson;
  if (row.engine !== obj.active_engine || row.kind !== obj.bot_type || (high !== undefined && high !== obj.high_protection)) {
    obj.active_engine = row.engine;
    obj.bot_type = row.kind;
    if (high !== undefined) obj.high_protection = high;
    configJson = JSON.stringify(obj);
    if (Buffer.byteLength(configJson) > 8192) return invalid();
  }
  return { ...switches, configJson };
}

async function applyBatch(tx: IDatabase, rows: Source[], policy: Policies, stats: Stats, lease: DistributedLease) {
  const repo = new BotDiagnosisRecoveryConfigRepository(tx);
  const current = await repo.findMany(rows);
  for (const [i, row] of rows.entries()) {
    const old = current[i];
    const next = nextConfig(row, old, policy, stats);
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
  const rows = await db.query<Source>(`SELECT ${columns}, active_engine AS engine, bot_type AS kind,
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

export function reconcileDiagnosisScope(db: IDatabase) {
  return new DistributedLockService(new DistributedLockRepository(db)).withLease({
    environment: 'prod', scene: 'diagnosis-scope', tenantId: 'teamclaw', resourceKey: 'hourly',
    leaseMs: 60000, renewEveryMs: 15000, minIntervalMs: 3600000,
  }, lease => run(db, lease));
}

const started = new WeakSet<IDatabase>();
export function startDiagnosisSync(db: IDatabase) {
  if (started.has(db)) return;
  started.add(db);
  const tick = async () => {
    const begin = performance.now();
    try {
      const result = await reconcileDiagnosisScope(db);
      if (result.acquired) {
        const stats = { ...result.value, elapsedMs: Math.round(performance.now() - begin) };
        if (stats.invalid || stats.missing || stats.protected) console.warn('[diagnosis-scope] targets require review', stats);
        else console.info('[diagnosis-scope] hourly', stats);
      }
    } catch (error) {
      console.error('[diagnosis-scope] hourly reconciliation failed', { reason: error instanceof Error ? error.name : 'unknown' });
    }
    setTimeout(tick, 60000).unref();
  };
  void tick();
}
