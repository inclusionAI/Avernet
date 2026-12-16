import { pageRecoverySummaries } from './monitoring-page-recovery-summaries.js';
import type { RecoveryReader } from '../services/monitoring/contracts.js';
import { appendRecoveryResult } from "./monitoring-recovery-results.js";
import type { MonitoringRecoveryResult } from "../services/monitoring/contracts.js";
import type { IDatabase, Row } from "@avernet/clawweb-shared/server/db";
import { CHECK_VERSION, DIAGNOSIS_VERSION, DIAGNOSIS_V3_VERSION, DIAGNOSIS_V4_VERSION, MonitoringError, type BotCheck, type DiagnosisEvent, type DiagnosisItem,
  type DiagnosisPage, type DiagnosisQuery, type MonitoringStore, type MonitoringTarget, type ResolvedReport, type MonitoringWindow } from "../services/monitoring/contracts.js";
import { parseCheck, parseDiagnosis } from "../services/monitoring/validation.js";
import { buildRecoveryTarget } from "../services/monitoring/session-recovery-trigger.js";
import type { RecoveryRequest } from "../services/repair/session-recovery/contracts.js";
import { CHECKS_TABLE, DIAGNOSES_TABLE, verifyMonitoringSchema } from "./monitoring-schema-check.js";

import { target, targetKey, targetParams, targetWhere } from '../services/monitoring/target.js';
import { readMonitoringSummaries } from './monitoring-summaries.js';
const fields = {
  entityId: "entity_id", env: "env", schemaVersion: "schema_version", eventId: "event_id", botId: "bot_id", engine: "engine", sessionKey: "session_key",
  sessionId: "session_id", sessionNasPath: "session_nas_path", traceId: "trace_id", occurredAt: "occurred_at_ms", diagnosedAt: "diagnosed_at_ms",
  decision: "decision", tcFaultLabel: "tc_fault_label", confidence: "confidence_json",
  businessProblemCategory: "business_problem_category", businessProblemSubtype: "business_problem_subtype",
  systemDiagnosis: "system_diagnosis", businessDiagnosis: "business_diagnosis", handlerName: "handler_name",
  humanIntervention: "human_intervention", runtimeIdentity: "runtime_identity",
} satisfies Partial<Record<keyof DiagnosisEvent, string>>;
const columns = Object.values(fields);
function integer(value: unknown): number {
  if ((typeof value !== "number" && typeof value !== "string") || value === "") throw new Error("Invalid stored integer");
  const n = Number(value);
  if (!Number.isSafeInteger(n)) throw new Error("Invalid stored integer");
  return n;
}
function iso(value: unknown): string | null {
  return value == null ? null : new Date(integer(value)).toISOString();
}
function eventFromRow(row: Row): DiagnosisEvent {
  const event: Record<string, unknown> = {};
  for (const [key, col] of Object.entries(fields)) event[key] = row[col];
  // Read-only projection of historical v1 rows; HTTP validators still reject v1.
  if (event.schemaVersion === "claw-monitoring/diagnosis-event/v1") event.schemaVersion = DIAGNOSIS_VERSION;
  if (event.schemaVersion === DIAGNOSIS_V3_VERSION || event.schemaVersion === DIAGNOSIS_V4_VERSION) {
    event.runtimeIdentity = row.runtime_identity == null ? null : JSON.parse(String(row.runtime_identity));
  } else {
    delete event.runtimeIdentity;
  }
  event.diagnosisId = row.event_id;
  event.occurredAt = iso(row.occurred_at_ms);
  event.diagnosedAt = iso(row.diagnosed_at_ms);
  event.confidence = row.confidence_json == null ? null : JSON.parse(String(row.confidence_json));
  const intervention = integer(row.human_intervention);
  if (intervention !== 0 && intervention !== 1) throw new Error("Invalid stored intervention");
  event.humanIntervention = intervention === 1;
  return parseDiagnosis(event, String(row.event_id));
}
function checkFromRow(row: Row): BotCheck {
  return parseCheck({ schemaVersion: CHECK_VERSION, botId: row.bot_id, entityId: row.entity_id, env: row.env, engine: row.engine,
    checkedAt: iso(row.checked_at_ms), lastSuccessfulCheckAt: iso(row.last_successful_check_at_ms), status: row.status }, integer(row.checked_at_ms));
}
function item(event: DiagnosisEvent): DiagnosisItem {
  const { eventId: _event, engine: _engine, runtimeIdentity: _runtimeIdentity, sessionNasPath: _sessionNasPath, diagnosticExt: _diagnosticExt, ...result } = event;
  return result;
}
// NAS and usage metadata are first-write-only.
function diagnosisContent(event: DiagnosisEvent): string {
  const { sessionNasPath: _path, diagnosticExt: _diagnosticExt, ...content } = event;
  return JSON.stringify(content);
}
function isDuplicate(error: unknown): boolean {
  const e = error as { code?: string; errno?: number };
  return e?.code === "SQLITE_CONSTRAINT_UNIQUE" || e?.code === "ER_DUP_ENTRY" || e?.errno === 1062;
}
function conflict(code: "EVENT_CONFLICT" | "CHECK_CONFLICT" = "EVENT_CONFLICT"): never { throw new MonitoringError(code, "同一编号或检查时间已有不同内容，未覆盖原记录。"); }

/** Single-statement reads provide a consistent snapshot. Writes are autocommitted atomic statements.
 * No async BEGIN on the shared SQLite connection, and no process-local lock masquerading as deduplication.
 */
export class MonitoringRepository implements MonitoringStore {
  private ready: Promise<void> | null = null;
  constructor(private readonly db: IDatabase) {}
  private async run<T>(fn: () => Promise<T>): Promise<T> {
    try {
      this.ready ??= verifyMonitoringSchema(this.db).catch((error) => { this.ready = null; throw error; });
      await this.ready;
      return await fn();
    } catch (error) {
      if (error instanceof MonitoringError && ["EVENT_CONFLICT", "CHECK_CONFLICT", "RESULT_TARGET_NOT_FOUND", "RESULT_CONFLICT"].includes(error.code)) throw error;
      this.ready = null;
      throw new MonitoringError("NOT_READY", "监控存储暂不可用或表结构不兼容。");
    }
  }
  async summaries(targets: readonly MonitoringTarget[], window: MonitoringWindow) {
    return this.run(() => readMonitoringSummaries(this.db, targets.map(target), window));
  }
  /** Internal lookup only. Never return an unfiltered runtime identity to a client. */
  async repairIncident(eventId: string, botId: string, env: string) {
    const [row] = await this.db.query(
      `SELECT ${columns.join(', ')} FROM ${DIAGNOSES_TABLE} WHERE event_id = ? AND bot_id = ? AND env = ?`,
      [eventId, botId, env]);
    if (!row) return;
    const event = eventFromRow(row);
    if (event.eventId !== eventId || event.botId !== botId || event.env !== env) return;
    const target = buildRecoveryTarget(event);
    if (!target) return null;
    return { target, sessionKey: event.sessionKey, sessionId: event.sessionId, traceId: event.traceId,
      faultAt: event.occurredAt ? Date.parse(event.occurredAt) : undefined };
  }

  /** Resolve the report for an already-authorized recovery task. */
  async diagnosisForRecovery(request: RecoveryRequest) {
    return this.run(async () => {
      const rows = await this.db.query(
        `SELECT ${columns.join(', ')} FROM ${DIAGNOSES_TABLE} WHERE event_id = ? AND bot_id = ? AND env = ?`,
        [request.event_id, request.target.bot_id, request.target.env],
      );
      for (const row of rows) {
        const event = eventFromRow(row);
        const recoveryTarget = buildRecoveryTarget(event);
        if (event.eventId !== request.event_id || event.sessionKey !== request.session_key
          || recoveryTarget?.bot_id !== request.target.bot_id || recoveryTarget.entity_id !== request.target.entity_id
          || recoveryTarget.env !== request.target.env || recoveryTarget.engine !== request.target.engine) continue;
        const { diagnosisId, decision, diagnosedAt, handlerName, businessProblemCategory, businessDiagnosis, systemDiagnosis } = event;
        return { diagnosisId, decision, diagnosedAt, handlerName, businessProblemCategory, businessDiagnosis, systemDiagnosis };
      }
      return null;
    });
  }
  async listCheckedTargets(): Promise<MonitoringTarget[]> {
    return this.run(async () => {
      // Enrollment is defined by a persisted bot-check. Diagnosis-only rows are
      // intentionally excluded from the browser's monitored scope.
      const rows = await this.db.query(`SELECT bot_id, entity_id, env FROM ${CHECKS_TABLE}
        ORDER BY bot_id, entity_id, env`);
      return rows.map((row) => target({ botId: String(row.bot_id), entityId: String(row.entity_id), env: String(row.env) }));
    });
  }

  async listTargets(): Promise<MonitoringTarget[]> {
    return this.run(async () => {
      // Both tables are authoritative: checks discover quiet bots; diagnoses preserve history.
      // UNION deduplicates in one DB snapshot, including records written by other instances.
      const rows = await this.db.query(`SELECT bot_id, entity_id, env FROM ${CHECKS_TABLE}
        UNION SELECT bot_id, entity_id, env FROM ${DIAGNOSES_TABLE} ORDER BY bot_id, entity_id, env`);
      return rows.map((row) => target({ botId: String(row.bot_id), entityId: String(row.entity_id), env: String(row.env) }));
    });
  }
  async insertDiagnosis(input: ResolvedReport<DiagnosisEvent>, receivedAt: number): Promise<boolean> {
    const resolved = target(input.target);
    const event = parseDiagnosis(input.wire, input.wire.eventId);
    if (targetKey(event) !== targetKey(resolved)) throw new MonitoringError("INVALID_IDENTITY", "上报与解析身份不一致。");
    return this.run(async () => {
      const values = Object.keys(fields).map((name) => {
        const value = event[name as keyof typeof fields];
        if (name === "occurredAt" || name === "diagnosedAt") return value === null ? null : Date.parse(String(value));
        if (name === "humanIntervention") return value ? 1 : 0;
        if (name === "sessionNasPath") return value ?? null;
        if (name === "runtimeIdentity") return value == null ? null : JSON.stringify(value);
        if (name === "confidence") return value === null ? null : JSON.stringify(value);
        return value;
      });
      const diagnosticExtJson = event.diagnosticExt === undefined ? null : JSON.stringify(event.diagnosticExt);
      try {
        const params = [...values, receivedAt, diagnosticExtJson];
        const result = await this.db.exec(`INSERT INTO ${DIAGNOSES_TABLE} (${columns.join(", ")}, received_at_ms, diagnostic_ext_json)
          VALUES (${params.map(() => "?").join(", ")})`, params);
        if (result.affectedRows !== 1) throw new Error("Insert did not persist");
        return true;
      } catch (error) {
        if (!isDuplicate(error)) throw error;
        const [row] = await this.db.query(`SELECT ${columns.join(", ")} FROM ${DIAGNOSES_TABLE} WHERE event_id = ?`, [event.eventId]);
        if (!row) throw new Error("Duplicate not yet visible");
        if (row.schema_version !== event.schemaVersion || row.entity_id !== resolved.entityId || row.env !== resolved.env || diagnosisContent(eventFromRow(row)) !== diagnosisContent(event)) conflict();
        return false;
      }
    });
  }
  async appendRecoveryResult(result: MonitoringRecoveryResult): Promise<boolean> {
    return this.run(() => appendRecoveryResult(this.db, result));
  }
  async applyCheck(input: ResolvedReport<BotCheck>, receivedAt: number): Promise<boolean> {
    const resolved = target(input.target);
    const check = parseCheck(input.wire, receivedAt);
    if (targetKey(check) !== targetKey(resolved)) throw new MonitoringError("INVALID_IDENTITY", "上报与解析身份不一致。");
    return this.run(async () => {
      const checkedMs = Date.parse(check.checkedAt), successMs = check.lastSuccessfulCheckAt === null ? null : Date.parse(check.lastSuccessfulCheckAt);
      // CAS retries resolve concurrent inserts/updates across processes using the unique key and old timestamp.
      for (let attempt = 0; attempt < 8; attempt++) {
        const [row] = await this.db.query(`SELECT * FROM ${CHECKS_TABLE} WHERE ${targetWhere()}`, targetParams(resolved));
        if (!row) {
          try {
            const result = await this.db.exec(`INSERT INTO ${CHECKS_TABLE}
              (bot_id, entity_id, env, engine, checked_at_ms, last_successful_check_at_ms, status, received_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
            [...targetParams(resolved), check.engine, checkedMs, successMs, check.status, receivedAt]);
            if (result.affectedRows !== 1) throw new Error("Insert did not persist");
            return true;
          } catch (error) { if (isDuplicate(error)) continue; throw error; }
        }
        if (row.engine !== check.engine) conflict("CHECK_CONFLICT");
        const previous = integer(row.checked_at_ms);
        if (previous > checkedMs) return false;
        if (previous === checkedMs) {
          if (JSON.stringify(checkFromRow(row)) !== JSON.stringify(check)) conflict("CHECK_CONFLICT");
          return false;
        }
        const result = await this.db.exec(`UPDATE ${CHECKS_TABLE} SET engine = ?, checked_at_ms = ?,
          last_successful_check_at_ms = ?, status = ?, received_at_ms = ? WHERE ${targetWhere()} AND checked_at_ms = ?`,
        [check.engine, checkedMs, successMs, check.status, receivedAt, ...targetParams(resolved), previous]);
        if (result.affectedRows === 1) return true;
      }
      throw new Error("Concurrent check updates; retry later");
    });
  }
  async readStatus(input: MonitoringTarget): Promise<{ check: BotCheck | null; count: number }> {
    const resolved = target(input);
    return this.run(async () => {
      const [row] = await this.db.query(`SELECT counts.diagnosis_count, checks.* FROM
        (SELECT COUNT(*) AS diagnosis_count FROM ${DIAGNOSES_TABLE} WHERE ${targetWhere()}) counts
        LEFT JOIN ${CHECKS_TABLE} checks ON ${targetWhere("checks.")}`, [...targetParams(resolved), ...targetParams(resolved)]);
      if (!row) throw new Error("Missing count result");
      return { check: row.bot_id == null ? null : checkFromRow(row), count: integer(row.diagnosis_count) };
    });
  }
  async hasDiagnosisHistory(input: MonitoringTarget): Promise<boolean> {
    return this.run(async () => (await this.db.query(`SELECT 1 FROM ${DIAGNOSES_TABLE} WHERE ${targetWhere()} LIMIT 1`, targetParams(target(input)))).length !== 0);
  }
  async listDiagnoses(input: MonitoringTarget, query: DiagnosisQuery, reader?: RecoveryReader): Promise<DiagnosisPage> {
    return this.run(async () => {
      const resolved = target(input);
      const botId = resolved.botId;
      const conditions = [targetWhere()], params: unknown[] = targetParams(resolved);
      if (query.startMs !== null) { conditions.push("occurred_at_ms >= ?"); params.push(query.startMs); }
      if (query.endMs !== null) { conditions.push("occurred_at_ms < ?"); params.push(query.endMs); }
      // Facets use only Bot + dates, never the current page or selected type/result/keyword.
      // This is a separate read: newly ingested options may precede/follow the list snapshot.
      const pairs = await this.db.query(`SELECT DISTINCT business_problem_category, business_problem_subtype
        FROM ${DIAGNOSES_TABLE} WHERE ${conditions.join(" AND ")}
        AND business_problem_category IS NOT NULL AND business_problem_category <> ''
        ORDER BY business_problem_category, business_problem_subtype`, [...params]);
      const categories = new Map<string, Set<string>>();
      for (const row of pairs) {
        const category = String(row.business_problem_category);
        if (!categories.has(category)) categories.set(category, new Set());
        if (row.business_problem_subtype != null && row.business_problem_subtype !== "") categories.get(category)!.add(String(row.business_problem_subtype));
      }
      const problemTypes = [...categories].map(([category, subtypes]) => ({ category, subtypes: [...subtypes] }));
      if (query.businessProblemCategory) { conditions.push("business_problem_category = ?"); params.push(query.businessProblemCategory); }
      if (query.businessProblemSubtype) { conditions.push("business_problem_subtype = ?"); params.push(query.businessProblemSubtype); }
      if (query.keyword) {
        // '!' avoids SQL-mode-dependent backslash escaping; a backslash in the bound pattern is literal.
        const pattern = `%${query.keyword.toLowerCase().replace(/[!%_]/g, "!$&")}%`;
        const searchable = ["event_id", "session_key", "session_id", "trace_id", "tc_fault_label", "business_problem_category", "business_problem_subtype"];
        conditions.push(`(${searchable.map((c) => `LOWER(${c}) LIKE ? ESCAPE '!'`).join(" OR ")})`);
        params.push(...searchable.map(() => pattern));
      }
      const where = conditions.join(" AND ");
      const filter = query.decision === "ALL" ? "" : " AND decision = ?";
      const selected = query.decision === "ALL" ? params : [...params, query.decision];
      const order = "CASE WHEN occurred_at_ms IS NULL THEN 1 ELSE 0 END, occurred_at_ms DESC, event_id DESC";
      // One statement rather than independent count/list queries: same snapshot even with concurrent ingestion.
      const rows = await this.db.query(`SELECT counts.*, page.* FROM
        (SELECT COUNT(*) AS all_count,
          COALESCE(SUM(CASE WHEN decision = 'ALERT' THEN 1 ELSE 0 END), 0) AS alert_count,
          COALESCE(SUM(CASE WHEN decision = 'PASS' THEN 1 ELSE 0 END), 0) AS pass_count,
          COALESCE(SUM(CASE WHEN decision = 'UNRESOLVED' THEN 1 ELSE 0 END), 0) AS unresolved_count
         FROM ${DIAGNOSES_TABLE} WHERE ${where}) counts
        LEFT JOIN (SELECT ${columns.join(", ")} FROM ${DIAGNOSES_TABLE} WHERE ${where}${filter}
          ORDER BY ${order} LIMIT ? OFFSET ?) page ON 1 = 1
        ORDER BY ${order}`, [...params, ...selected, query.pageSize, (query.page - 1) * query.pageSize]);
      if (!rows.length) throw new Error("Missing count result");
      const counts = { all: integer(rows[0].all_count), alert: integer(rows[0].alert_count), pass: integer(rows[0].pass_count), unresolved: integer(rows[0].unresolved_count) };
      const total = counts[query.decision.toLowerCase() as keyof typeof counts];
      const events = rows.filter(row => row.event_id != null).map(eventFromRow);
      const summaries = reader && await pageRecoverySummaries(this.db, events, reader);
      return { botId, page: query.page, pageSize: query.pageSize, total, totalPages: Math.ceil(total / query.pageSize), counts, problemTypes,
        items: events.map(event => ({ ...item(event), ...(summaries && { recoverySummary: summaries.get(event.eventId) }) })) };
    });
  }
}
