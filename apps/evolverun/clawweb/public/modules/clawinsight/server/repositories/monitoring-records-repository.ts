import type { IDatabase, Row } from '@avernet/clawweb-shared/server/db';
import { MonitoringError, type MonitoringTarget } from '../services/monitoring/contracts.js';
import type { MonitoringRecord, MonitoringRecordDetail, MonitoringRecordPage, MonitoringRecordQuery, MonitoringRecordsStore } from '../services/monitoring/records.js';
import { verifyMonitoringSchema } from './monitoring-schema-check.js';

/** SQL-only TC projection. Scope and filters are applied before pagination; no task artifacts are scanned. */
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
    const resultValue = (index: string, field: string) => `JSON_UNQUOTE(JSON_EXTRACT(d.self_healing_results, CONCAT('$[', ${index}, '].${field}')))`;
    // The deployed database access parser rejects JSON_TABLE. Expand only scoped histories using its supported recursive CTE.
    const reportedCte = sqlite ? '' : `reported_results(eventId, itemIndex, taskId, resultVersion, effect) AS (
      SELECT d.event_id, 0, CAST(${resultValue('0', 'task_id')} AS CHAR(128)),
        CAST(${resultValue('0', 'result_version')} AS UNSIGNED), CAST(${resultValue('0', 'effect')} AS CHAR(32))
      FROM diagnoses d WHERE JSON_LENGTH(COALESCE(d.self_healing_results, '[]')) > 0
      UNION ALL
      SELECT d.event_id, r.itemIndex + 1, CAST(${resultValue('r.itemIndex + 1', 'task_id')} AS CHAR(128)),
        CAST(${resultValue('r.itemIndex + 1', 'result_version')} AS UNSIGNED), CAST(${resultValue('r.itemIndex + 1', 'effect')} AS CHAR(32))
      FROM reported_results r JOIN diagnoses d ON d.event_id = r.eventId
      WHERE r.itemIndex + 1 < JSON_LENGTH(d.self_healing_results)
    ),`;
    const reportedEffect = sqlite
      ? `(SELECT JSON_EXTRACT(result.value, '$.effect') FROM json_each(COALESCE(d.self_healing_results, '[]')) result
          WHERE JSON_EXTRACT(result.value, '$.task_id') = t.task_id ORDER BY CAST(JSON_EXTRACT(result.value, '$.result_version') AS INTEGER) DESC LIMIT 1)`
      : `(SELECT r.effect FROM reported_results r WHERE BINARY r.eventId = BINARY d.event_id AND BINARY r.taskId = BINARY t.task_id
          ORDER BY r.resultVersion DESC LIMIT 1)`;
    const normal = "d.decision = 'PASS' AND d.handler_name = 'COMPLETED' AND d.tc_fault_label IS NULL";
    const concat = (parts: string[]) => sqlite ? parts.join(' || ') : `CONCAT(${parts.join(', ')})`;
    const conclusion = `CASE WHEN d.event_id IS NULL THEN '未提供诊断' WHEN d.decision = 'UNRESOLVED' THEN '未判定'
      WHEN ${normal} THEN '正常' ELSE ${concat(["COALESCE(NULLIF(NULLIF(d.business_problem_category, ''), '正常'), '未分类')",
        "CASE WHEN d.business_problem_subtype IS NULL OR d.business_problem_subtype = '' THEN '' ELSE " + concat(["'／'", 'd.business_problem_subtype']) + ' END'])} END`;
    const columns = `${conclusion} AS conclusion, d.event_id AS diagnosisId, d.diagnosed_at_ms AS diagnosedAtMs,
      d.business_diagnosis AS businessDiagnosis, d.system_diagnosis AS systemDiagnosis`;
    const sql = `WITH ${sqlite ? '' : 'RECURSIVE '}diagnoses AS (
      SELECT d.* FROM insight_monitoring_diagnose d WHERE (${diagnosisScope})${diagnosisSelector}
    ), tasks AS (
      SELECT t.*, ${task('$.request.event_id')} AS eventId, ${task('$.request.target.entity_id')} AS targetOwner,
        ${task('$.request.target.env')} AS targetEnv
      FROM ce_tasks t WHERE t.task_type = 'session_recovery' AND t.user_id = ? AND (${taskScope})${taskSelector}
    ), ${reportedCte} records AS (
      SELECT ${concat(["'task:'", 't.task_id'])} AS recordId, t.task_id AS taskId, t.bot_id AS botId,
        t.targetOwner AS entityId, t.targetEnv AS env, ${task('$.request.session_key')} AS sessionKey,
        ${task('$.status')} AS status, ${task('$.phase')} AS phase,
        COALESCE(${reportedEffect}, 'unknown') AS effect,
        ${task('$.completionReason')} AS completionReason, ${created} AS createdAtMs,
        COALESCE(d.diagnosed_at_ms, ${created}) AS timeMs,
        SUBSTR(COALESCE(d.business_diagnosis, ${task('$.request.diagnosis')}, ''), 1, 1200) AS overview, ${columns}
      FROM tasks t LEFT JOIN diagnoses d ON d.event_id = t.eventId AND d.bot_id = t.bot_id AND d.env = t.targetEnv
        AND ${task('$.simulation')} IS NULL
      WHERE t.targetOwner = t.user_id 
      UNION ALL
      SELECT ${concat(["'diagnosis:'", 'd.event_id'])}, NULL, d.bot_id, d.entity_id, d.env, d.session_key,
        CASE WHEN ${normal} THEN 'not_needed' ELSE 'not_created' END, NULL, NULL, NULL, NULL, d.diagnosed_at_ms,
        SUBSTR(COALESCE(d.business_diagnosis, ''), 1, 1200), ${columns}
      FROM diagnoses d WHERE NOT EXISTS (SELECT 1 FROM tasks t WHERE t.eventId = d.event_id
        AND t.bot_id = d.bot_id AND t.targetEnv = d.env AND t.targetOwner = t.user_id AND ${task('$.simulation')} IS NULL)
    )`;
    const window: string[] = [];
    if (query?.startMs != null) { window.push('timeMs >= ?'); params.push(query.startMs); }
    if (query?.endMs != null) { window.push('timeMs < ?'); params.push(query.endMs); }
    return { sql: sql.replace('records AS (', 'all_records AS (') + `, records AS (SELECT * FROM all_records${window.length ? ' WHERE ' + window.join(' AND ') : ''})`, params };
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
      const conditions: string[] = [], filters: unknown[] = [];
      if (query.needsOwner) conditions.push("(status = 'waiting_owner' OR (status = 'completed' AND completionReason = 'owner_handoff'))");
      if (query.succeeded) conditions.push("(status = 'completed' AND effect = 'recovered' AND COALESCE(completionReason, '') <> 'user_continued')");
      for (const key of ['status', 'conclusion', 'effect'] as const) if (query[key]) {
        conditions.push(`${key} = ?`); filters.push(query[key]);
        if (key === 'effect' && query.effect === 'unknown') conditions.push("COALESCE(completionReason, '') <> 'no_recovery_needed'");
      }
      const where = conditions.length ? ` WHERE ${conditions.join(' AND ')}` : '';
      const order = 'timeMs DESC, recordId DESC';
      const rows = await this.db.query(`${source.sql} SELECT counts.total, page.* FROM
        (SELECT COUNT(*) AS total FROM records${where}) counts LEFT JOIN
        (SELECT * FROM records${where} ORDER BY ${order} LIMIT ? OFFSET ?) page ON 1 = 1 ORDER BY ${order}`,
        [...source.params, ...filters, ...filters, query.pageSize, (query.page - 1) * query.pageSize]);
      const facets = await this.db.query<{ conclusion: string }>(`${source.sql} SELECT DISTINCT conclusion FROM records ORDER BY conclusion`, source.params);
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
      const [row] = await this.db.query(`${source.sql} SELECT * FROM records WHERE ${diagnosisId ? 'diagnosisId' : 'recordId'} = ?
        ORDER BY createdAtMs DESC, recordId DESC LIMIT 1`, [...source.params, diagnosisId ?? recordId]);
      return row ? { ...this.item(row), recordId, businessDiagnosis: row.businessDiagnosis == null ? null : String(row.businessDiagnosis),
        systemDiagnosis: row.systemDiagnosis == null ? null : String(row.systemDiagnosis) } : null;
    });
  }
}
