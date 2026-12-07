import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import type { DiagnosisEvent, RecoveryReader, RecoverySummary } from '../services/monitoring/contracts.js';
import { buildRecoveryTarget } from '../services/monitoring/session-recovery-trigger.js';
import { RECOVERY_COMPLETION_REASONS } from '../services/repair/session-recovery/task-contracts.js';
import { recoveryEventRemark } from './repair/recovery-event-remark.js';
import { DIAGNOSES_TABLE } from './monitoring-schema-check.js';

const placeholders = (keys: readonly string[]) => keys.map(() => '?').join(',');
const effects = ['recovered', 'not_recovered', 'unknown', 'not_intervened'];
type Task = Extract<RecoverySummary, { kind: 'task' }>;
function reportedEffect(raw: string | null, eventId: string, taskId: string): Task['effect'] | undefined {
  const history: unknown = raw === null ? [] : JSON.parse(raw);
  if (!Array.isArray(history)) throw new Error('Invalid result history');
  let version = 0, effect: Task['effect'] | undefined;
  for (const result of history) {
    if (result?.event_id !== eventId || result.task_id !== taskId) continue;
    if (!Number.isSafeInteger(result.result_version) || result.result_version < 1 || !effects.includes(result.effect)) throw new Error('Invalid result');
    if (result.result_version > version) { version = result.result_version; effect = result.effect; }
  }
  return effect;
}

// Extract only the fields needed by the row. In particular, do not transfer legacy inline
// evidence, request text, artifact references or runtime credentials to this reader.
function taskColumns(sqlite: boolean) {
  const field = (path: string) => `JSON_EXTRACT(config_json, '$.${path}')`;
  const shared = sqlite ? "JSON_TYPE(config_json, '$.shared') = 'true'"
    : `JSON_TYPE(${field('shared')}) = 'BOOLEAN' AND ${field('shared')} = true`;
  return `JSON_OBJECT('taskId', ${field('taskId')}, 'status', ${field('status')}, 'phase', ${field('phase')},
    'completionReason', ${field('completionReason')}, 'shared', CASE WHEN ${shared} THEN 1 ELSE 0 END,
    'simulation', CASE WHEN ${field('simulation')} IS NULL OR LOWER(${sqlite ? "JSON_TYPE(config_json, '$.simulation')" : `JSON_TYPE(${field('simulation')})`}) = 'null' THEN 0 ELSE 1 END,
    'eventId', ${field('request.event_id')}, 'sessionKey', ${field('request.session_key')},
    'bot', ${field('request.target.bot_id')}, 'owner', ${field('request.target.entity_id')},
    'engine', ${field('request.target.engine')}, 'env', ${field('request.target.env')},
    'artifactStorage', ${field('artifactStorage')}, 'displayProjection', ${field('displayProjection')}, 'inlineEffect', ${field('judgment.effect')})`;
}

/** Only called after directory authorization and pagination. No artifact or timeline reads. */
export async function pageRecoverySummaries(db: IDatabase, events: DiagnosisEvent[], reader: RecoveryReader) {
  const result = new Map<string, RecoverySummary>();
  if (!events.length) return result;
  const byRemark = new Map(events.map(event => [recoveryEventRemark(event.eventId), event]));
  const pending = new Map<string, Task>();
  try {
    const remarks = [...byRemark.keys()];
    const rows = await db.query<{task_id: string; remark: string; config_json: string}>(
      `SELECT task_id, remark, ${taskColumns(db.dbType === 'sqlite')} AS config_json FROM ce_tasks WHERE bot_id = ? AND task_type = 'session_recovery'
       AND remark IN (${placeholders(remarks)}) AND (? = 1 OR user_id = ? OR JSON_EXTRACT(config_json, '$.shared') = true) ORDER BY id DESC`,
      [events[0].botId, ...remarks, Number(reader.isAdmin), reader.userId]);
    for (const row of rows) {
      const event = byRemark.get(row.remark);
      if (!event || result.has(event.eventId)) continue;
      try {
        const c = typeof row.config_json === 'string' ? JSON.parse(row.config_json) : row.config_json;
        const target = buildRecoveryTarget(event);
        // COSEC: directory admins do not inherit recovery admin rights. Apply task ACL and exact runtime target.
        if (!target || c.simulation || c.eventId !== event.eventId || c.sessionKey !== event.sessionKey
          || target.bot_id !== c.bot || target.entity_id !== c.owner
          || target.engine !== c.engine || target.env !== c.env
          || !(reader.isAdmin || c.owner === reader.userId || c.shared === 1)) continue;
        if (row.task_id !== c.taskId || !['running','waiting_owner','waiting_effect','completed','failed','canceled'].includes(c.status)
          || !['assess','observe','plan','apply','verify'].includes(c.phase)
          || c.completionReason != null && !RECOVERY_COMPLETION_REASONS.includes(c.completionReason)) throw new Error('Invalid task state');
        const projection = c.displayProjection;
        if (projection != null && (projection?.schema !== 1 || !effects.includes(projection.effect))) throw new Error('Invalid projection');
        const effect = projection ? projection.effect : c.artifactStorage === 2 ? undefined : c.inlineEffect ?? undefined;
        if (effect !== undefined && !effects.includes(effect)) throw new Error('Invalid effect');
        const task: Task = { kind: 'task', taskId: row.task_id, status: c.status, phase: c.phase, completionReason: c.completionReason ?? null,
          effect: effect ?? 'unknown', effectSource: effect === undefined ? 'none' : 'task' };
        result.set(event.eventId, task);
        if (!projection && c.artifactStorage === 2) pending.set(event.eventId, task);
      } catch { result.set(event.eventId, { kind: 'unavailable' }); }
    }
    for (const event of events) if (!result.has(event.eventId)) result.set(event.eventId, { kind: 'none' });
  } catch { for (const event of events) result.set(event.eventId, { kind: 'unavailable' }); }
  if (pending.size) {
    const ids = [...pending.keys()];
    try {
      const rows = await db.query<{event_id: string; self_healing_results: string | null}>(
        `SELECT event_id, self_healing_results FROM ${DIAGNOSES_TABLE} WHERE event_id IN (${placeholders(ids)})`, ids);
      for (const {event_id, self_healing_results} of rows) {
        const task = pending.get(event_id);
        if (!task) continue;
        try {
          const effect = reportedEffect(self_healing_results, event_id, task.taskId);
          if (effect) result.set(event_id, { ...task, effect, effectSource: 'reported' });
        } catch { result.set(event_id, { kind: 'unavailable' }); }
      }
    } catch { for (const id of ids) result.set(id, { kind: 'unavailable' }); }
  }
  const unavailable = [...result.values()].filter(v => v.kind === 'unavailable').length;
  if (unavailable) console.warn('[monitoring] recovery summaries unavailable', { count: unavailable });
  return result;
}
