import type { IDatabase, Row } from '@avernet/clawweb-shared/server/db';
import { MonitoringError, type MonitoringTarget } from '../services/monitoring/contracts.js';
import type { MonitoringRecord, MonitoringRecordDetail, MonitoringRecordPage, MonitoringRecordQuery, MonitoringRecordsStore } from '../services/monitoring/records.js';
import { verifyMonitoringSchema } from './monitoring-schema-check.js';

/** Scoped TC projection. Filter before paging; hydrate only the selected page without reading task artifacts. */
export class MonitoringRecordsRepository implements MonitoringRecordsStore {
  private ready: Promise<void> | undefined;
  constructor(private readonly db: IDatabase) {}
  private async run<T>(read: () => Promise<T>): Promise<T> {
    try {
      await (this.ready ??= verifyMonitoringSchema(this.db).catch(error => { this.ready = undefined; throw error; }));
      return await read();
    } catch (error) {
      if (error instanceof MonitoringError) throw error;
      throw new MonitoringError('NOT_READY', '诊断自愈记录暂时无法读取。');
    }
  }
  private source(targets: readonly MonitoringTarget[], ownerId: string, query?: MonitoringRecordQuery, recordId?: string) {
    const selected = targets.filter(t => (!query?.botId || t.botId === query.botId) && (!query?.env || t.env === query.env));
    if (!selected.length) return null;
    const sqlite = this.db.dbType === 'sqlite';
    const extract = (json: string, path: string) => sqlite ? `JSON_EXTRACT(${json}, '${path}')` : `JSON_UNQUOTE(JSON_EXTRACT(${json}, '${path}'))`;
    const task = (path: string) => extract('t.config_json', path);
    const params: unknown[] = [];
    const diagnosisScope = selected.map(t => { params.push(t.botId, t.entityId, t.env); return '(d.bot_id = ? AND d.entity_id = ? AND d.env = ?)'; }).join(' OR ');
    const recordType = recordId?.split(':', 1)[0];
    const rawId = recordId?.slice(recordId.indexOf(':') + 1);
    let diagnosisSelector = '', taskSelector = '';
    if (recordType === 'diagnosis') { diagnosisSelector = ' AND d.event_id = ?'; params.push(rawId); }
    if (recordType === 'task') {
      diagnosisSelector = ` AND d.event_id = (SELECT ${extract('lookup.config_json', '$.request.event_id')} FROM ce_tasks lookup WHERE lookup.task_id = ? AND lookup.user_id = ? AND lookup.task_type = 'session_recovery')`;
      params.push(rawId, ownerId);
    }
    params.push(ownerId);
    const taskScope = selected.map(t => { params.push(t.botId, t.env); return `(t.bot_id = ? AND ${task('$.request.target.env')} = ?)`; }).join(' OR ');
    if (recordType === 'diagnosis') { taskSelector = ` AND ${task('$.request.event_id')} = ?`; params.push(rawId); }
    if (recordType === 'task') { taskSelector = ' AND t.task_id = ?'; params.push(rawId); }
    const created = sqlite ? 't.gmt_create * 1000' : 'UNIX_TIMESTAMP(t.gmt_create) * 1000';
    const normal = "d.decision = 'PASS' AND d.handler_name = 'COMPLETED' AND d.tc_fault_label IS NULL";
    const concat = (parts: string[]) => sqlite ? parts.join(' || ') : `CONCAT(${parts.join(', ')})`;
    const conclusion = `CASE WHEN d.event_id IS NULL THEN '未提供诊断' WHEN d.decision = 'UNRESOLVED' THEN '未判定'
      WHEN ${normal} THEN '正常' ELSE ${concat(["COALESCE(NULLIF(NULLIF(d.business_problem_category, ''), '正常'), '未分类')",
        "CASE WHEN d.business_problem_subtype IS NULL OR d.business_problem_subtype = '' THEN '' ELSE " + concat(["'／'", 'd.business_problem_subtype']) + ' END'])} END`;
    const columns = `${conclusion} AS conclusion, d.event_id AS diagnosisId, d.diagnosed_at_ms AS diagnosedAtMs`;
    const sql = `WITH diagnoses AS (
      SELECT d.event_id, d.bot_id, d.entity_id, d.env, d.session_key, d.diagnosed_at_ms,
        d.decision, d.handler_name, d.tc_fault_label, d.business_problem_category, d.business_problem_subtype, d.latest_recovery_effect
      FROM insight_monitoring_diagnose d WHERE (${diagnosisScope})${diagnosisSelector}
    ), tasks AS (
      SELECT t.task_id, t.bot_id, t.user_id, t.gmt_create, t.config_json, ${task('$.request.event_id')} AS eventId, ${task('$.request.target.entity_id')} AS targetOwner,
        ${task('$.request.target.env')} AS targetEnv
      FROM ce_tasks t WHERE t.task_type = 'session_recovery' AND t.user_id = ? AND (${taskScope})${taskSelector}
    ), all_records AS (
      SELECT ${concat(["'task:'", 't.task_id'])} AS recordId, t.task_id AS taskId, t.bot_id AS botId,
        t.targetOwner AS entityId, t.targetEnv AS env, ${task('$.request.session_key')} AS sessionKey,
        ${task('$.status')} AS status, ${task('$.phase')} AS phase,
        ${task('$.completionReason')} AS completionReason, ${created} AS createdAtMs,
        COALESCE(d.diagnosed_at_ms, ${created}) AS timeMs, COALESCE(d.latest_recovery_effect, 'unknown') AS effect,
        ${columns}
      FROM tasks t LEFT JOIN diagnoses d ON d.event_id = t.eventId AND d.bot_id = t.bot_id AND d.env = t.targetEnv
        AND ${task('$.simulation')} IS NULL
      WHERE t.targetOwner = t.user_id 
      UNION ALL
      SELECT ${concat(["'diagnosis:'", 'd.event_id'])}, NULL, d.bot_id, d.entity_id, d.env, d.session_key,
        CASE WHEN ${normal} THEN 'not_needed' ELSE 'not_created' END, NULL, NULL, NULL, d.diagnosed_at_ms, NULL, ${columns}
      FROM diagnoses d
    )`;
    return { sql, params };
  }
  /** Resolve task/diagnosis membership once, before any date or status filters. */
  private records(source: string) {
    const diagnosisKey = this.db.dbType === 'sqlite' ? 'diagnosisId COLLATE BINARY' : 'BINARY diagnosisId';
    return `${source}, matched_records AS (
      SELECT all_records.*, MAX(CASE WHEN taskId IS NOT NULL THEN 1 ELSE 0 END)
        OVER (PARTITION BY ${diagnosisKey}) AS hasTask FROM all_records
    ), records AS (
      SELECT recordId, taskId, botId, entityId, env, sessionKey, status, phase, completionReason,
        createdAtMs, timeMs, effect, conclusion, diagnosisId, diagnosedAtMs
      FROM matched_records WHERE taskId IS NOT NULL OR hasTask = 0
    )`;
  }
  /** Page rows and their bodies share a database statement/read snapshot. */
  private pageContent() {
    const diagnosis = this.db.dbType === 'sqlite'
      ? "JSON_EXTRACT(taskBody.config_json, '$.request.diagnosis')"
      : "JSON_UNQUOTE(JSON_EXTRACT(taskBody.config_json, '$.request.diagnosis'))";
    return {
      columns: `SUBSTR(COALESCE(body.business_diagnosis, ${diagnosis}, ''), 1, 1200) AS overview,
        body.business_diagnosis AS businessDiagnosis, body.system_diagnosis AS systemDiagnosis`,
      joins: `LEFT JOIN insight_monitoring_diagnose body ON body.event_id = page.diagnosisId
        LEFT JOIN ce_tasks taskBody ON taskBody.task_id = page.taskId AND taskBody.user_id = ? AND taskBody.task_type = 'session_recovery'`,
    };
  }
  private item(row: Row): MonitoringRecord {
    const nullable = (value: unknown) => value == null || value === 'null' ? null : String(value);
    return { recordId: String(row.recordId), diagnosisId: nullable(row.diagnosisId), taskId: nullable(row.taskId),
      botId: String(row.botId), entityId: String(row.entityId), env: String(row.env), sessionKey: nullable(row.sessionKey),
      conclusion: String(row.conclusion), diagnosedAtMs: row.diagnosedAtMs == null ? null : Number(row.diagnosedAtMs),
      createdAtMs: row.createdAtMs == null ? null : Number(row.createdAtMs), status: row.status as MonitoringRecord['status'],
      phase: nullable(row.phase), effect: nullable(row.effect) as MonitoringRecord['effect'],
      completionReason: nullable(row.completionReason), overview: String(row.overview ?? '') };
  }
  async list(targets: readonly MonitoringTarget[], ownerId: string, query: MonitoringRecordQuery): Promise<MonitoringRecordPage> {
    return this.run(async () => {
      const source = this.source(targets, ownerId, query);
      if (!source) return { items: [], total: 0, page: query.page, pageSize: query.pageSize, conclusions: [] };
      const window: string[] = [], times: unknown[] = [];
      if (query.startMs != null) { window.push('timeMs >= ?'); times.push(query.startMs); }
      if (query.endMs != null) { window.push('timeMs < ?'); times.push(query.endMs); }
      const conditions = [...window], filters: unknown[] = [];
      if (query.needsOwner) conditions.push("(status = 'waiting_owner' OR (status = 'completed' AND completionReason = 'owner_handoff'))");
      if (query.succeeded) conditions.push("(status = 'completed' AND COALESCE(completionReason, '') <> 'user_continued' AND effect = 'recovered')");
      for (const key of ['status', 'conclusion', 'effect'] as const) if (query[key]) {
        conditions.push(`${key} = ?`); filters.push(query[key]);
      }
      if (query.effect === 'unknown') conditions.push("COALESCE(completionReason, '') <> 'no_recovery_needed'");
      const sql = `${this.records(source.sql)}, candidates AS (SELECT * FROM records${conditions.length ? ' WHERE ' + conditions.join(' AND ') : ''})`;
      const body = this.pageContent();
      const rows = await this.db.query(`${sql}, page AS (
        SELECT * FROM candidates ORDER BY timeMs DESC, recordId DESC LIMIT ? OFFSET ?
      ) SELECT counts.total, page.*, ${body.columns}
      FROM (SELECT COUNT(*) AS total FROM candidates) counts LEFT JOIN page ON 1 = 1
      ${body.joins} ORDER BY page.timeMs DESC, page.recordId DESC`,
      [...source.params, ...times, ...filters, query.pageSize, (query.page - 1) * query.pageSize, ownerId]);
      // DISTINCT conclusions need no task/diagnosis suppression: linked rows share their diagnosis time and conclusion.
      // Facets intentionally ignore status/effect filters and never read bodies or histories.
      const facets = await this.db.query<{ conclusion: string }>(`${source.sql} SELECT DISTINCT conclusion FROM all_records${window.length ? ' WHERE ' + window.join(' AND ') : ''} ORDER BY conclusion`, [...source.params, ...times]);
      return { items: rows.filter(row => row.recordId != null).map(row => this.item(row)), total: Number(rows[0]?.total ?? 0),
        page: query.page, pageSize: query.pageSize, conclusions: facets.map(row => row.conclusion) };
    });
  }
  async detail(targets: readonly MonitoringTarget[], ownerId: string, recordId: string): Promise<MonitoringRecordDetail | null> {
    return this.run(async () => {
      if (!/^(?:diagnosis|task):.+$/.test(recordId)) return null;
      const source = this.source(targets, ownerId, undefined, recordId);
      if (!source) return null;
      const diagnosisId = recordId.startsWith('diagnosis:') ? recordId.slice('diagnosis:'.length) : null;
      const body = this.pageContent();
      const [row] = await this.db.query(`${this.records(source.sql)}, page AS (
        SELECT * FROM records WHERE ${diagnosisId ? 'diagnosisId' : 'recordId'} = ?
        ORDER BY createdAtMs DESC, recordId DESC LIMIT 1
      ) SELECT page.*, ${body.columns} FROM page ${body.joins}`, [...source.params, diagnosisId ?? recordId, ownerId]);
      return row ? { ...this.item(row), recordId, businessDiagnosis: row.businessDiagnosis == null ? null : String(row.businessDiagnosis),
        systemDiagnosis: row.systemDiagnosis == null ? null : String(row.systemDiagnosis) } : null;
    });
  }
}
