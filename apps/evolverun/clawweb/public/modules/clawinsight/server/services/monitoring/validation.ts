import {
  CHECK_VERSION, DIAGNOSIS_VERSION, DIAGNOSIS_V3_VERSION, DIAGNOSIS_V4_VERSION, MonitoringError,
  type BotCheck, type DiagnosticExt, type DiagnosisEvent, type DiagnosisQuery, type RuntimeIdentity,
} from "./contracts.js";
import { validActionEvent } from "./action-policy.js";
import { id, target } from "./target.js";
export { id } from "./target.js";

export function invalid(message = "上报字段不符合契约。"): never {
  throw new MonitoringError("INVALID_EVENT", message);
}
export function record(input: unknown, allowed: readonly string[]): Record<string, unknown> {
  if (!input || typeof input !== "object" || Array.isArray(input)) invalid();
  const value = input as Record<string, unknown>;
  if (Object.keys(value).some((key) => !allowed.includes(key))) invalid("包含未约定的字段。");
  return value;
}
export function oneOf<T extends string>(value: unknown, values: readonly T[]): T {
  if (typeof value !== "string" || !values.includes(value as T)) invalid();
  return value as T;
}
export function nullableText(value: unknown, max: number): string | null {
  if (value == null) return null;
  if (typeof value !== "string") invalid();
  if ([...value].length > max) throw new MonitoringError("PAYLOAD_TOO_LARGE", "字段长度超限。");
  // Unpaired UTF-16 surrogates cannot round-trip through a UTF-8 business database.
  if (/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(value)) invalid();
  return value;
}
function calendar(value: string): boolean {
  const date = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}
export function timestamp(value: unknown): string {
  if (typeof value !== "string") invalid("时间必须包含时区和秒。");
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?(Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!match || !calendar(match[1]) || +match[2] > 23 || +match[3] > 59 || +match[4] > 59) invalid("时间无效。");
  if (match[6] !== "Z" && (+match[6].slice(1, 3) > 23 || +match[6].slice(4) > 59)) invalid();
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) invalid();
  const iso = date.toISOString();
  if (!/^\d{4}-/.test(iso)) invalid();
  return iso;
}
function reportIdentity(v: Record<string, unknown>, version: string) {
  if (v.schemaVersion !== version) throw new MonitoringError("INVALID_IDENTITY", "上报身份或版本无效。");
  try {
    return target({ botId: v.botId as string, entityId: v.entityId as string, env: v.env as string });
  } catch { throw new MonitoringError("INVALID_IDENTITY", "上报身份或版本无效。"); }
}
const diagnosisKeys = ["entityId", "env", "schemaVersion", "eventId", "diagnosisId", "botId", "engine", "sessionKey", "sessionId", "traceId",
  "occurredAt", "diagnosedAt", "decision", "tcFaultLabel", "confidence", "businessProblemCategory",
  "businessProblemSubtype", "systemDiagnosis", "businessDiagnosis", "handlerName", "humanIntervention"];
/** Full credentials object; normalization must not interpret/trim field values. */
export function parseRuntimeIdentity(input: unknown): RuntimeIdentity | null {
  if (input === null) return null;
  if (!input || typeof input !== "object" || Array.isArray(input)) invalid("运行身份必须是对象或 null。");
  const entries = Object.entries(input);
  if (!entries.length || entries.some(([key, value]) => !key || typeof value !== "string")) invalid("运行身份必须是字符串字典。");
  const unicode = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u;
  if (entries.some(([key, value]) => unicode.test(key) || unicode.test(value))) invalid();
  // fromEntries defines own data properties, including __proto__, without invoking setters.
  const result: RuntimeIdentity = Object.fromEntries(entries.sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0));
  if (Buffer.byteLength(JSON.stringify(result), "utf8") > 32 * 1024) {
    throw new MonitoringError("PAYLOAD_TOO_LARGE", "运行身份大小超限。");
  }
  return result;
}
function parseDiagnosticExt(input: unknown): DiagnosticExt {
  const ext = record(input, ["usage", "context"]);
  const { input_tokens, output_tokens } = record(ext.usage, ["input_tokens", "output_tokens"]);
  const count = (value: unknown): number | null => {
    if (value === null) return null;
    if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) invalid("诊断计数必须是非负安全整数或 null。");
    return value;
  };
  const result: DiagnosticExt = { usage: { input_tokens: count(input_tokens), output_tokens: count(output_tokens) } };
  if ("context" in ext) {
    const { input_chars } = record(ext.context, ["input_chars"]);
    result.context = { input_chars: count(input_chars) };
  }
  return result;
}
export function parseDiagnosis(input: unknown, key: string | undefined): DiagnosisEvent {
  const v = record(input, [...diagnosisKeys, "runtimeIdentity", "sessionNasPath", "diagnosticExt"]);
  const version = v.schemaVersion === DIAGNOSIS_V4_VERSION ? DIAGNOSIS_V4_VERSION : v.schemaVersion === DIAGNOSIS_V3_VERSION ? DIAGNOSIS_V3_VERSION : DIAGNOSIS_VERSION;
  const identity = reportIdentity(v, version);
  if (version === DIAGNOSIS_V4_VERSION && [...diagnosisKeys, "runtimeIdentity"].some(k => !(k in v))) invalid("v4 必须包含完整标签及身份字段。");
  if (version === DIAGNOSIS_VERSION && "runtimeIdentity" in v) invalid("包含未约定的字段。");
  const runtimeIdentity = version !== DIAGNOSIS_VERSION ? parseRuntimeIdentity(v.runtimeIdentity) : null;
  const eventId = id(v.eventId);
  if (id(v.diagnosisId) !== eventId || key !== eventId) invalid();
  const engine = oneOf(v.engine, ["OC", "TE"]);
  const decision = oneOf(v.decision, ["ALERT", "PASS", "UNRESOLVED"]);
  const confidence = v.confidence ?? null;
  if (confidence !== null && (typeof confidence !== "number" || !Number.isFinite(confidence) || confidence < 0 || confidence > 1)) invalid();
  if (version !== DIAGNOSIS_V4_VERSION && decision !== "ALERT" && confidence !== null) invalid();
  const tcFaultLabel = nullableText(v.tcFaultLabel, 128);
  if (version !== DIAGNOSIS_V4_VERSION && decision === "PASS" && tcFaultLabel !== null) invalid();
  const sessionKey = nullableText(v.sessionKey, 1024);
  const sessionId = nullableText(v.sessionId, 255);
  const sessionNasPath = nullableText(v.sessionNasPath, 4096);
  if (sessionNasPath !== null && (!sessionNasPath.startsWith("/") || /[\\\u0000-\u001f\u007f-\u009f]/.test(sessionNasPath)
    || sessionNasPath.split("/").some(part => part === "." || part === ".."))) invalid("会话 NAS 路径无效。");
  const traceId = nullableText(v.traceId, 255);
  if ([sessionKey, sessionId, traceId].some((s) => s !== null && !s.trim()) || (engine === "TE" && !traceId)) invalid();
  if (typeof v.humanIntervention !== "boolean") invalid();
  const event: DiagnosisEvent = {
    ...(version !== DIAGNOSIS_VERSION ? { schemaVersion: version, runtimeIdentity } : { schemaVersion: version }),
    eventId, diagnosisId: eventId, ...identity, engine,
    sessionKey, sessionId, traceId, occurredAt: v.occurredAt == null ? null : timestamp(v.occurredAt),
    ...(sessionNasPath !== null ? { sessionNasPath } : {}),
    ...("diagnosticExt" in v ? { diagnosticExt: parseDiagnosticExt(v.diagnosticExt) } : {}),
    diagnosedAt: timestamp(v.diagnosedAt), decision, tcFaultLabel, confidence,
    businessProblemCategory: nullableText(v.businessProblemCategory, 128),
    businessProblemSubtype: nullableText(v.businessProblemSubtype, 128),
    systemDiagnosis: nullableText(v.systemDiagnosis, 8000), businessDiagnosis: nullableText(v.businessDiagnosis, 8000),
    handlerName: nullableText(v.handlerName, 128), humanIntervention: v.humanIntervention,
  };
  if (version === DIAGNOSIS_V4_VERSION && !validActionEvent(event)) invalid("诊断标签与告警判定不一致。");
  return event;
}
export function parseCheck(input: unknown, now: number): BotCheck {
  const v = record(input, ["schemaVersion", "botId", "entityId", "env", "engine", "checkedAt", "lastSuccessfulCheckAt", "status"]);
  const identity = reportIdentity(v, CHECK_VERSION);
  if (!("lastSuccessfulCheckAt" in v)) invalid();
  const checkedAt = timestamp(v.checkedAt);
  const lastSuccessfulCheckAt = v.lastSuccessfulCheckAt === null ? null : timestamp(v.lastSuccessfulCheckAt);
  if (Date.parse(checkedAt) > now + 300_000 || (lastSuccessfulCheckAt !== null && Date.parse(lastSuccessfulCheckAt) > Date.parse(checkedAt))) invalid();
  return { schemaVersion: CHECK_VERSION, ...identity, engine: oneOf(v.engine, ["OC", "TE"]),
    checkedAt, lastSuccessfulCheckAt, status: oneOf(v.status, ["HEALTHY", "ERROR", "UNKNOWN", "PAUSED"]) };
}
export function parseQuery(input: Record<string, unknown>): DiagnosisQuery {
  const v = record(input, ["startDate", "endDate", "decision", "keyword", "page", "pageSize", "businessProblemCategory", "businessProblemSubtype"]);
  if (Object.values(v).some((x) => typeof x !== "string")) invalid("查询参数不能重复或嵌套。");
  const date = (value: unknown): string | null => {
    if (value === undefined) return null;
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || !calendar(value)) invalid("日期无效。");
    return value;
  };
  const start = date(v.startDate), end = date(v.endDate);
  if (start && end && start > end) invalid("起始日期晚于结束日期。");
  const positive = (x: unknown, fallback: number): number => {
    if (x === undefined) return fallback;
    if (typeof x !== "string" || !/^[1-9]\d*$/.test(x) || +x > 2147483647) invalid("页码无效。");
    return +x;
  };
  const pageSize = positive(v.pageSize, 10);
  if (![10, 20, 50].includes(pageSize)) invalid();
  const keyword = ((v.keyword ?? "") as string).trim();
  if ([...keyword].length > 200) invalid("关键词过长。");
  const category = ((v.businessProblemCategory ?? "") as string).trim();
  const subtype = ((v.businessProblemSubtype ?? "") as string).trim();
  if ([category, subtype].some(value => [...value].length > 128)) invalid("业务问题类型过长。");
  if (subtype && !category) invalid("选择业务问题子类型前请先选择类型。");
  return { ...(category ? { businessProblemCategory: category } : {}), ...(subtype ? { businessProblemSubtype: subtype } : {}), startMs: start ? Date.parse(`${start}T00:00:00+08:00`) : null,
    endMs: end ? Date.parse(`${end}T00:00:00+08:00`) + 86400000 : null,
    decision: oneOf(v.decision ?? "ALL", ["ALL", "ALERT", "PASS", "UNRESOLVED"]),
    keyword, page: positive(v.page, 1), pageSize };
}
