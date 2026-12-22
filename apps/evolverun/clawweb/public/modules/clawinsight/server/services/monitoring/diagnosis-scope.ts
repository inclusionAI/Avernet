import { createHash, timingSafeEqual } from 'node:crypto';
import type { AppConfigRepository } from '@avernet/clawevolve/server/repositories/app-config-repository';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { MonitoringError } from './contracts.js';
import { supportsDiagnosis } from './diagnosis-policy.js';
import { target, targetKey } from './target.js';

/** One read-only collector credential for all shards. Read the current digest on every request. */
export async function authorizeDiagnosisScope(app: Pick<AppConfigRepository, 'findByKey'>, authorization?: string) {
  const match = /^Bearer +([A-Za-z0-9._~+/-]+=*)$/i.exec(authorization ?? '');
  const denied = () => new MonitoringError('UNAUTHENTICATED', 'Diagnosis scope authentication required');
  if (!match) throw denied();
  let expected: unknown;
  try {
    const row = await app.findByKey('diagnosis_scope_auth');
    if (row?.enabled === 1) expected = JSON.parse(row.config_json)?.token_sha256;
  } catch { /* Unavailable and malformed configuration both fail closed. */ }
  if (typeof expected !== 'string' || !/^[a-f0-9]{64}$/i.test(expected)) {
    throw new MonitoringError('NOT_READY', 'Diagnosis scope authentication unavailable');
  }
  const actual = createHash('sha256').update(match[1]).digest();
  if (!timingSafeEqual(actual, Buffer.from(expected, 'hex'))) throw denied();
}

export function diagnosisShard(botId: string, entityId: string): string {
  const digest = createHash('sha256').update(JSON.stringify([botId, entityId])).digest('hex');
  return String(Number(BigInt(`0x${digest}`) % 10n) + 1).padStart(2, '0');
}

function invalid(): never { throw new MonitoringError('INVALID_EVENT', 'Invalid diagnosis scope request'); }
function unavailable(): never { throw new MonitoringError('NOT_READY', 'Incomplete diagnosis scope'); }
type Candidate = { id: string; bot_id: string; entity_id: string };
type Detail = Candidate & { env: string; version: number; diagnosis_enabled: number; config_json: string };
function project(row: Detail, onInvalid: () => void) {
  const { id, bot_id, entity_id, env, version, diagnosis_enabled } = row;
  if (!/^[1-9]\d*$/.test(id) || env !== 'prod' || !Number.isSafeInteger(version) || version < 1) unavailable();
  const result = { id, bot_id, entity_id, env, version, diagnosis_enabled };
  if (diagnosis_enabled === 0) return result;
  if (diagnosis_enabled !== 1) unavailable();
  const disabled = { ...result, diagnosis_enabled: 0 };
  const malformed = () => { onInvalid(); return disabled; };
  let config;
  try { config = JSON.parse(row.config_json); } catch { return malformed(); }
  if (!config || typeof config !== 'object' || Array.isArray(config)) return malformed();
  const { active_engine, bot_type, high_protection, diagnosis_user_input_contains } = config;
  const team_key = config.team_key === undefined ? config.diagnosis_team_key : config.team_key;
  if (typeof active_engine !== 'string' || !active_engine || typeof bot_type !== 'string' || !bot_type) return malformed();
  if (!supportsDiagnosis(active_engine, bot_type, diagnosis_user_input_contains)) return disabled;
  const engine = active_engine === 'openclaw' ? 'OC' : 'TE';
  if (typeof team_key !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,63}$/.test(team_key)
    || typeof high_protection !== 'boolean') return malformed();
  return { ...result, engine, bot_type, high_protection, team_key,
    ...(diagnosis_user_input_contains === undefined ? {} : { diagnosis_user_input_contains }) };
}

export async function readDiagnosisScope(db: IDatabase, query: Record<string, unknown>) {
  const { env, shardId, mode, since } = query;
  if (typeof shardId !== 'string' || !/^(0[1-9]|10)$/.test(shardId) || env !== 'prod'
    || (mode !== 'full' && mode !== 'delta') || Object.keys(query).some(k => !['env','shardId','mode','since'].includes(k))) invalid();
  let lower = 0;
  if (mode === 'delta') {
    if (typeof since !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)$/.test(since)) invalid();
    lower = Date.parse(since) / 1000;
    if (!Number.isSafeInteger(lower) || lower < 1 || new Date(`${since.slice(0, 19)}Z`).toISOString().slice(0,19) !== since.slice(0,19)) invalid();
  } else if (since !== undefined) invalid();
  return db.transaction(async tx => {
    const [clock] = await tx.query<{ ms: number }>(`SELECT ${tx.dialect.nowMsSql} AS ms`);
    const upper = Math.floor(Number(clock.ms) / 1000);
    if (!Number.isSafeInteger(upper) || upper <= 0) unavailable();
    if (lower > upper) invalid();
    const stamp = tx.dbType === 'sqlite' ? '?' : 'FROM_UNIXTIME(?)';
    const cast = tx.dbType === 'sqlite' ? 'TEXT' : 'CHAR';
    const fields = `CAST(id AS ${cast}) AS id, bot_id, entity_id`;
    const condition = mode === 'full' ? 'diagnosis_enabled = 1' : `gmt_modified >= ${stamp} AND gmt_modified < ${stamp}`;
    const candidates = await tx.query<Candidate>(`SELECT ${fields} FROM ce_bot_diagnosis_recovery_config WHERE env = ? AND ${condition}`,
      mode === 'full' ? [env] : [env, lower - 1, upper]);
    const selected = candidates.filter(r => diagnosisShard(r.bot_id, r.entity_id) === shardId);
    const seen = new Set<string>();
    const items = [];
    let malformed = 0;
    for (let offset = 0; offset < selected.length; offset += 100) {
      const batch = selected.slice(offset, offset + 100);
      const rows = await tx.query<Detail>(`SELECT ${fields}, env, version, diagnosis_enabled, config_json
        FROM ce_bot_diagnosis_recovery_config WHERE id IN (${batch.map(() => '?').join(',')})`, batch.map(r => r.id));
      const expected = new Map(batch.map(row => [row.id, row]));
      for (const row of rows) {
        const original = expected.get(row.id);
        if (!original || row.bot_id !== original.bot_id || row.entity_id !== original.entity_id
          || (mode === 'full' && row.diagnosis_enabled !== 1)) unavailable();
        expected.delete(row.id);
        const key = targetKey(target({ botId: row.bot_id, entityId: row.entity_id, env }));
        if (seen.has(key)) unavailable();
        seen.add(key);
        const item = project(row, () => { malformed++; });
        if (mode === 'delta' || item.diagnosis_enabled === 1) items.push(item);
      }
      if (expected.size) unavailable();
    }
    if (malformed) console.warn('[diagnosis-scope] invalid metadata', { shardId, mode, count: malformed });
    return { shardId, env, mode, nextSince: new Date(upper * 1000).toISOString().replace('.000Z','Z'), count: items.length, items };
  }, { isolation: 'repeatable-read' });
}
