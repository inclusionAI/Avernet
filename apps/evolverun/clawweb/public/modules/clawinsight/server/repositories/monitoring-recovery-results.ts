import { isDeepStrictEqual } from "node:util";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { MonitoringError, type MonitoringRecoveryResult } from "../services/monitoring/contracts.js";
import { parseRecoveryResult } from "../services/monitoring/recovery-result-validation.js";
import { DIAGNOSES_TABLE } from "./monitoring-schema-check.js";

/** Replay accepted arrival order, ignoring versions superseded within their own task. */
function latestRecoveryEffect(entries: readonly MonitoringRecoveryResult[]): MonitoringRecoveryResult["effect"] | null {
  const versions = new Map<string, number>();
  let effect: MonitoringRecoveryResult["effect"] | null = null;
  for (const entry of entries) {
    if (entry.result_version > (versions.get(entry.task_id) ?? 0)) {
      versions.set(entry.task_id, entry.result_version);
      effect = entry.effect;
    }
  }
  return effect;
}

/** Cross-process compare-and-swap, never a read followed by an unconditional overwrite. */
export async function appendRecoveryResult(db: IDatabase, input: MonitoringRecoveryResult): Promise<boolean> {
  const result = parseRecoveryResult(input);
  for (let attempt = 0; attempt < 8; attempt++) {
    // Only the original self-healing task may report an effect for this diagnosis.
    const eventId = "JSON_EXTRACT(t.config_json, '$.request.event_id')";
    const [row] = await db.query(`SELECT d.self_healing_results FROM ${DIAGNOSES_TABLE} d
      JOIN ce_tasks t ON t.task_id = ? AND t.task_type = 'session_recovery'
      WHERE d.event_id = ? AND ${db.dbType === "sqlite" ? eventId : `JSON_UNQUOTE(${eventId})`} = d.event_id`,
      [result.task_id, result.event_id]);
    if (!row) throw new MonitoringError("RESULT_TARGET_NOT_FOUND", "原诊断记录或对应的自愈任务不存在。");
    const previous = row.self_healing_results;
    if (previous !== null && typeof previous !== "string") throw new Error("Invalid stored recovery history");
    const history: unknown = previous === null ? [] : JSON.parse(previous);
    if (!Array.isArray(history)) throw new Error("Recovery history must be an array");
    // Corrupt history is not disposable. Fail without resetting it or appending over it.
    const entries = history.map(parseRecoveryResult);
    if (entries.some(entry => entry.event_id !== result.event_id)) throw new Error("Recovery history target mismatch");
    const existing = entries.find(entry => entry.task_id === result.task_id && entry.result_version === result.result_version);
    if (existing) {
      if (isDeepStrictEqual(existing, result)) return false;
      throw new MonitoringError("RESULT_CONFLICT", "同一任务和版本已有不同结果，未覆盖原记录。");
    }
    const next = [...entries, result];
    const serialized = JSON.stringify(next);
    // MEDIUMTEXT's byte capacity, not a count limit or a truncation policy.
    if (Buffer.byteLength(serialized, "utf8") > 16_777_215) throw new Error("Recovery history capacity exceeded");
    const comparison = previous === null ? "self_healing_results IS NULL"
      : db.dbType === "sqlite" ? "self_healing_results IS ?"
        : "CAST(self_healing_results AS BINARY) = CAST(? AS BINARY)";
    const params = [serialized, latestRecoveryEffect(next), result.event_id, ...(previous === null ? [] : [previous])];
    const updated = await db.exec(`UPDATE ${DIAGNOSES_TABLE} SET self_healing_results = ?, latest_recovery_effect = ? WHERE event_id = ? AND ${comparison}`, params);
    if (updated.affectedRows === 1) return true;
    if (updated.affectedRows !== 0) throw new Error("Unexpected recovery update count");
  }
  throw new Error("Concurrent recovery updates; retry later");
}
