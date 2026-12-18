import { createHash } from "node:crypto";
import {
  parseBotRuntimeIdentity,
  type BotTargetResolver,
  type BotTarget,
} from "@avernet/clawweb-shared/server/services/bot-runtime";
import { containsSecret, redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import type { MonitoringRepository } from "../../../repositories/monitoring-repository.js";
import { RuntimeTaskError } from "../common/runtime-error.js";
const isTraceId = (value: unknown): value is string => typeof value === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(value);
import type { RepairRequest } from "./contracts.js";

export type RepairSessionLookup = (
  input: BotTarget & { traceId?: string; sessionId?: string; engine: string },
) => Promise<{ sessionKey: string; sessionId?: string } | undefined>;

function invalid(name: string): never {
  throw new RuntimeTaskError(422, "invalid_repair_request", "修复请求字段无效 " + name);
}
function conflict(): never {
  throw new RuntimeTaskError(409, "repair_target_conflict", "故障记录、会话或运行目标不一致");
}
function record(input: unknown, fields: string[]): Record<string, unknown> {
  if (!input || typeof input !== "object" || Array.isArray(input) || Object.keys(input).some((k) => !fields.includes(k)))
    invalid("body");
  return input as Record<string, unknown>;
}
function text(input: unknown, field: string, limit: number) {
  if (
    typeof input !== "string" ||
    !input.trim() ||
    input.includes("\0") ||
    containsSecret(input) ||
    Buffer.byteLength(input) > limit
  )
    invalid(field);
  return input.trim();
}

export function parseRepair(raw: unknown, plane: string) {
  const body = record(raw, ["event_id", "target", "description", "diagnosis", "fault_at_ms", "trace_id", "session_id"]);
  const target = record(body.target, ["bot_id", "entity_id", "env", "stage", "release_version", "instance_id"]);
  const eventId = text(body.event_id, "event_id", 128);
  const botId = text(target.bot_id, "bot_id", 128),
    ownerId = text(target.entity_id, "entity_id", 128);
  if (
    !/^[A-Za-z0-9_.:-]+$/.test(eventId) ||
    !/^[A-Za-z0-9_-]+$/.test(botId) ||
    !/^[A-Za-z0-9_.@+-]+$/.test(ownerId) ||
    ownerId.includes("..")
  )
    invalid("identity");
  const environment = target.env;
  if (environment !== "pre" && environment !== "prod") invalid("env");
  const { stage, instance_id: deviceUuid, release_version: version } = target;
  if (deviceUuid !== undefined && typeof deviceUuid !== "string") invalid("target.instance_id");
  if (version !== undefined && typeof version !== "string") invalid("target.release_version");
  // A linked diagnosis may supply a missing stage.
  const locator = stage !== undefined
    ? parseBotRuntimeIdentity({ stage, deviceUuid, version })
    : deviceUuid !== undefined || version !== undefined ? { stage, deviceUuid, version } : undefined;
  const traceId = body.trace_id,
    sessionId = body.session_id,
    faultAt = body.fault_at_ms;
  if (traceId !== undefined && !isTraceId(traceId)) invalid("trace_id");
  if (sessionId !== undefined && (typeof sessionId !== "string" || !/^[A-Za-z0-9_-]{1,255}$/.test(sessionId)))
    invalid("session_id");
  if (faultAt !== undefined && (typeof faultAt !== "number" || !Number.isSafeInteger(faultAt) || faultAt <= 0))
    invalid("fault_at_ms");
  const description = text(body.description, "description", 4000);
  const diagnosis = body.diagnosis === undefined ? undefined : text(body.diagnosis, "diagnosis", 2000);
  const logical: BotTarget = { ownerId, botId, environment };
  const digest = (values: unknown[]) => createHash("sha256").update(JSON.stringify(values)).digest("hex");
  // Idempotency follows the submitted fields even when draft resolution ignores the version.
  const submitted = locator ? { ...logical, runtimeIdentity: { stage, deviceUuid, version } } : logical;
  const inputDigest = digest([submitted, description, diagnosis, traceId, sessionId, faultAt]);
  const key = "rr-" + digest(["runtime_repair", plane, eventId]);
  return {
    eventId,
    logical,
    locator,
    traceId,
    sessionId,
    faultAt,
    key,
    inputDigest,
    description: redactPersistableText(description, 4000),
    diagnosis: diagnosis && redactPersistableText(diagnosis, 2000),
  };
}

export function repairTaskId(event: string) {
  return (
    "RR-" +
    createHash("sha256")
      .update(JSON.stringify(["runtime_repair", event]))
      .digest("hex")
      .slice(0, 48)
  );
}

export async function resolveRepair(
  input: ReturnType<typeof parseRepair>,
  targets: BotTargetResolver,
  monitoring: Pick<MonitoringRepository, "repairIncident">,
  lookup: RepairSessionLookup,
) {
  const { eventId, logical, key, inputDigest, description, diagnosis } = input;
  const { botId, ownerId, environment } = logical;
  if (environment !== "pre" && environment !== "prod") invalid("env");
  const incident = await monitoring.repairIncident(eventId, botId, environment);
  if (incident === null) conflict();
  if (
    incident &&
    (incident.target.entity_id !== ownerId ||
      (input.traceId && incident.traceId && input.traceId !== incident.traceId) ||
      (input.sessionId && incident.sessionId && input.sessionId !== incident.sessionId))
  )
    conflict();
  const recorded =
    incident && "runtime_identity" in incident.target ? parseBotRuntimeIdentity(incident.target.runtime_identity) : undefined;
  const supplied = input.locator && input.locator.stage === undefined
    ? parseBotRuntimeIdentity({ ...input.locator, stage: recorded?.stage })
    : input.locator;
  if (
    recorded &&
    supplied &&
    (recorded.stage !== supplied.stage ||
      (recorded.version && supplied.version && recorded.version !== supplied.version) ||
      (recorded.deviceUuid && supplied.deviceUuid && recorded.deviceUuid !== supplied.deviceUuid))
  )
    conflict();
  const identity = recorded ? { ...supplied, ...recorded } : supplied;
  const live = await targets.resolve({ ...logical, ...(identity && { runtimeIdentity: identity }) });
  if (live.botId !== botId || live.ownerId !== ownerId || live.environment !== environment) conflict();
  if (live.botType === "service" && !identity) invalid("target.stage");
  if (live.botType !== "service" && identity) invalid("target");
  const engine =
    live.activeEngine === "openclaw"
      ? "OC"
      : live.activeEngine === "claude_code"
        ? "CC"
        : live.activeEngine === "teclaw"
          ? "TE"
          : invalid("active_engine");
  if (incident && engine !== incident.target.engine) conflict();
  const traceId = input.traceId ?? incident?.traceId ?? undefined;
  const sessionId = input.sessionId ?? incident?.sessionId ?? undefined;
  // A new physical session or trace must independently resolve to the recorded conversation.
  const additionalHint = (input.traceId && !incident?.traceId) || (input.sessionId && !incident?.sessionId);
  const session =
    incident?.sessionKey && !additionalHint
      ? { sessionKey: incident.sessionKey, sessionId }
      : traceId || sessionId
        ? await lookup({ ...logical, runtimeIdentity: identity, traceId, sessionId, engine })
        : undefined;
  if ((traceId || sessionId) && !session)
    throw new RuntimeTaskError(409, "repair_session_unresolved", "无法唯一核实原会话，请补充定位信息");
  if (incident?.sessionKey && session?.sessionKey !== incident.sessionKey) conflict();
  if (sessionId && session?.sessionId !== sessionId) conflict();
  const request: RepairRequest = {
    event_id: eventId,
    delivery_key: key,
    description,
    diagnosis,
    inputDigest,
    target: { bot_id: botId, entity_id: ownerId, env: environment, engine, runtime_identity: identity },
    session_key: session?.sessionKey ?? "",
    session_id: session?.sessionId,
    trace_id: traceId,
    fault_at_ms: input.faultAt ?? incident?.faultAt ?? undefined,
  };
  return { request, live };
}
