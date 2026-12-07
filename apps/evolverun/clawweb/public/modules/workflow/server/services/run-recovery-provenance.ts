import { createHash } from 'node:crypto';
import type { FlowRunRow } from "../repositories/flow-run-repository.js";

export type RecoveryLifecycleStage = "draft" | "verify" | "online";
export type RecoveryProvenanceRow = Pick<FlowRunRow, "workflow_id" | "parent_flow_id" | "origin_bot_id"
  | "origin_session_id" | "origin_session_key" | "launch_origin_json" | "recovery_launch_origin_digest" | "credentials_json" | "state_json" | "params_json">;

type LaunchOrigin = Readonly<{ botId: string; sessionId: string; sessionKey: string }>;

export type RecoveryProvenance = Readonly<{
  credentials: Readonly<Record<string, unknown>>;
  launchOrigin: LaunchOrigin | null;
  snapshots: readonly Readonly<Record<string, unknown>>[];
  lifecycleStage: RecoveryLifecycleStage | undefined;
}>;

export function readRecoveryProvenance(run: RecoveryProvenanceRow): RecoveryProvenance {
  // No-column hosts require the immutable registration event. Checkpoints and
  // legacy routing updates cannot provide the initial launch authority.
  const launchOrigin = run.recovery_launch_origin_digest !== undefined ? verifyLaunchOriginDigest(run)
    : run.launch_origin_json == null ? null : readLaunchOrigin(run.launch_origin_json);
  return provenanceFor(run, launchOrigin);
}

function provenanceFor(run: RecoveryProvenanceRow, launchOrigin: LaunchOrigin | null): RecoveryProvenance {
  const credentials = run.credentials_json == null || run.credentials_json === "" ? {} : recordedObject(run.credentials_json);
  return { credentials, launchOrigin, lifecycleStage: sourceStage(credentials), snapshots: checkpoints(run) };
}

export function isSafeBotRecoveryId(id: unknown): id is string {
  return typeof id === "string" && RECOVERY_SAFE_ID.test(id) && id !== "prototype" && !Object.hasOwn(Object.prototype, id);
}

/** Verify the Bot target for a host creating a new conversation (retry or rerun).
 * Missing launch evidence is not routing authority. Present evidence must agree;
 * an opaque journal digest cannot establish the Bot separately from its tuple. */
export function readBotRecoveryProvenance(run: RecoveryProvenanceRow & Pick<FlowRunRow, "flow_id" | "engine" | "root_flow_id">): RecoveryProvenance {
  if (run.engine !== "openclaw" || !isSafeBotRecoveryId(run.flow_id) || !isSafeBotRecoveryId(run.workflow_id)) {
    throw new RunRecoveryError("invalid_source");
  }
  if (run.root_flow_id != null) throw new RunRecoveryError("not_eligible");
  const launch = run.launch_origin_json == null ? null : readLaunchOrigin(run.launch_origin_json);
  const journal = run.recovery_launch_origin_digest == null ? null : verifyLaunchOriginDigest(run);
  // A missing old route is fine. An immutable registration contradicting a
  // still-present origin field is not: it could indicate a changed run target.
  if (launch && ((run.origin_session_id != null && launch.sessionId !== run.origin_session_id)
    || (run.origin_session_key != null && launch.sessionKey !== run.origin_session_key))) {
    throw new RunRecoveryError("invalid_source");
  }
  const provenance = provenanceFor(run, launch ?? journal);
  const bot = typeof run.origin_bot_id === "string" && run.origin_bot_id.length <= 255 && RECOVERY_BOT_ID.exec(run.origin_bot_id);
  if (!bot || provenance.credentials.BOT_ID !== bot[1] || provenance.credentials.OWNER_ID !== bot[2]) {
    throw new RunRecoveryError("invalid_source");
  }
  requireOriginalBot(run, provenance);
  for (const state of provenance.snapshots) {
    if (Object.hasOwn(state, "subworkflowMeta") || Object.hasOwn(state, "subworkflowFanouts")) throw new RunRecoveryError("not_eligible");
    if (state.flowId !== undefined && state.flowId !== run.flow_id) throw new RunRecoveryError("invalid_source");
    if (state.workflowSnapshot != null) {
      const definition = state.workflowSnapshot;
      if (typeof definition !== "object" || Array.isArray(definition)
        || ("id" in definition && definition.id !== run.workflow_id)) throw new RunRecoveryError("invalid_source");
    }
    if (state.originCredentials != null) {
      if (typeof state.originCredentials !== "string") throw new RunRecoveryError("invalid_source");
      const saved = recordedObject(state.originCredentials);
      for (const key of ["BOT_ID", "OWNER_ID", "CLIENT_ID", "BOT_TYPE", "STAGE"]) {
        if (Object.hasOwn(saved, key) && saved[key] !== provenance.credentials[key]) throw new RunRecoveryError("invalid_source");
      }
    }
  }
  return provenance;
}

const ERROR_MESSAGES = {
  bad_request: "Invalid recovery request",
  not_found: "Run not found",
  forbidden: "Run origin no longer matches the authorized scope",
  unavailable: "Run recovery is unavailable",
  target_unavailable: "Original Bot transport is unavailable",
  bot_run_unverified: "Original run could not be verified on the confirmed Bot; no command was sent",
  original_session_unavailable: "Original OpenClaw session could not be verified",
  retry_protocol_unavailable: "Original Bot does not support fenced retry",
  invalid_source: "Recorded run cannot be recovered",
  not_eligible: "Run or node is no longer eligible for retry",
} as const;

export class RunRecoveryError extends Error {
  constructor(readonly code: keyof typeof ERROR_MESSAGES) { super(ERROR_MESSAGES[code]); }
}

// Launch IDs are single tokens. Do not repair, trim, or change their case.
export const RECOVERY_SAFE_ID = /^[A-Za-z0-9_][A-Za-z0-9_.:~-]{0,254}$/;
export const RECOVERY_BOT_ID = /^([A-Za-z0-9_.~-]+):([A-Za-z0-9_.~-]+)$/;
const MANAGED_SESSION_KEY = /^agent:main:(?:session|default):([a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}):user:[A-Za-z0-9_.~-]+$/;

function recordedObject(json: string): Record<string, unknown> {
  try {
    const object: unknown = JSON.parse(json);
    if (object !== null && typeof object === "object" && !Array.isArray(object)) return object as Record<string, unknown>;
  } catch { /* Never propagate parser diagnostics from a recorded payload. */ }
  throw new RunRecoveryError("invalid_source");
}

function launchOriginFrom(botId: unknown, sessionId: unknown, sessionKey: unknown): LaunchOrigin | null {
  if (typeof botId !== "string" || botId.length > 255 || !RECOVERY_BOT_ID.test(botId)
    || !usableRecoverySessionId(sessionId) || !usableRecoverySessionId(sessionKey)) return null;
  if (sessionId !== sessionKey && MANAGED_SESSION_KEY.exec(sessionKey)?.[1] !== sessionId) return null;
  return { botId, sessionId, sessionKey };
}

/** Build the server-owned snapshot from the trusted engine's initial registration only. */
export function captureRecoveryLaunchOrigin(run: {
  originBotId?: string | null; originSessionId?: string | null; originSessionKey?: string | null;
}): string | null {
  const origin = launchOriginFrom(run.originBotId, run.originSessionId, run.originSessionKey);
  return origin && JSON.stringify(origin);
}

/** Only a hash of the canonical Bot/session tuple is written to the event. */
export function recoveryLaunchOriginDigest(canonicalOrigin: string): string {
  return createHash('sha256').update(canonicalOrigin).digest('hex');
}

function verifyLaunchOriginDigest(run: RecoveryProvenanceRow): LaunchOrigin {
  const origin = launchOriginFrom(run.origin_bot_id, run.origin_session_id, run.origin_session_key);
  if (!origin || run.recovery_launch_origin_digest !== recoveryLaunchOriginDigest(JSON.stringify(origin))) {
    throw new RunRecoveryError('invalid_source');
  }
  return origin;
}

function readLaunchOrigin(json: string): LaunchOrigin {
  const object = recordedObject(json);
  const origin = launchOriginFrom(object.botId, object.sessionId, object.sessionKey);
  if (!origin || Object.keys(object).length !== 3) throw new RunRecoveryError("invalid_source");
  return origin;
}

function sourceStage(credentials: Record<string, unknown>): RecoveryLifecycleStage | undefined {
  const { BOT_TYPE, STAGE } = credentials;
  // Bootloader writes STAGE= for personal Bots with no lifecycle stage.
  const stage = typeof STAGE === "string" ? STAGE.trim() || undefined : STAGE;
  if (stage != null && stage !== "draft" && stage !== "verify" && stage !== "online") throw new RunRecoveryError("invalid_source");
  if (BOT_TYPE === "personal") return undefined;
  if (stage === "draft" || stage === "verify" || stage === "online") return stage;
  return BOT_TYPE === "service" ? "online" : undefined;
}

export function usableRecoverySessionId(value: unknown): value is string {
  // BaaS session IDs can be native prefixed keys or bare IDs. Dashboard/cron keys
  // are TaskGuard routing keys, not evidence of an existing BaaS session.
  return typeof value === "string" && RECOVERY_SAFE_ID.test(value) && !/^agent:[^:]+:(?:dashboard|cron|workflow-trial):/i.test(value);
}

/** Treat a corroborated managed key and its bare UUID as the same old session. */
export function isFreshRecoverySession(session: string, previous: readonly unknown[]): boolean {
  const identity = (id: string) => MANAGED_SESSION_KEY.exec(id)?.[1] ?? id;
  const received = identity(session);
  return !previous.some(id => typeof id === "string" && identity(id) === received);
}

function checkpoints(run: RecoveryProvenanceRow): Record<string, unknown>[] {
  const snapshots = run.state_json == null ? [] : [recordedObject(run.state_json)];
  // Older runtimes store the checkpoint under an internal params key instead.
  const params = run.params_json == null ? {} : recordedObject(run.params_json);
  if (Object.hasOwn(params, "_clawmind_state")) {
    const saved = params._clawmind_state;
    if (!saved || typeof saved !== "string" && (typeof saved !== "object" || Array.isArray(saved))) {
      throw new RunRecoveryError("invalid_source");
    }
    snapshots.push(typeof saved === "string" ? recordedObject(saved) : saved as Record<string, unknown>);
  }
  for (const snapshot of snapshots) {
    if (snapshot.workflowId !== undefined && snapshot.workflowId !== run.workflow_id) throw new RunRecoveryError("invalid_source");
    if (Object.hasOwn(snapshot, "fanoutOrigin") || Object.hasOwn(snapshot, "_fanoutIdentity") || Object.hasOwn(snapshot, "_fanoutRevision")) throw new RunRecoveryError("not_eligible");
  }
  if (run.parent_flow_id != null) throw new RunRecoveryError("not_eligible");
  return snapshots;
}

export function requireOriginalBot(run: RecoveryProvenanceRow, provenance: RecoveryProvenance): string {
  const botId = run.origin_bot_id;
  if (!botId || !RECOVERY_BOT_ID.test(botId)) throw new RunRecoveryError("invalid_source");
  const { credentials, launchOrigin, snapshots } = provenance;
  // Legacy session updates may change the origin columns. Use independently
  // persisted launch evidence to detect edits; never use it as a fallback route.
  const { BOT_ID, OWNER_ID } = credentials;
  const fromCredentials = typeof BOT_ID === "string" && typeof OWNER_ID === "string" ? `${BOT_ID}:${OWNER_ID}` : undefined;
  const recorded = [launchOrigin?.botId, fromCredentials, ...snapshots.map(snapshot => snapshot.originBotId)].filter(value => value !== undefined);
  if (!recorded.length || recorded.some(value => value !== botId)) {
    throw new RunRecoveryError("invalid_source");
  }
  return botId;
}

export function requireOriginalSession(run: RecoveryProvenanceRow, { launchOrigin, snapshots }: RecoveryProvenance): string {
  const sessionId = run.origin_session_id;
  const sessionKey = run.origin_session_key;
  const recordedIds = [launchOrigin?.sessionId, ...snapshots.map(snapshot => snapshot.originSessionId)].filter(value => value !== undefined);
  const recordedKeys = [launchOrigin?.sessionKey, ...snapshots.map(snapshot => snapshot.originSessionKey)].filter(value => value !== undefined);
  if (!usableRecoverySessionId(sessionId) || !recordedIds.length || recordedIds.some(value => value !== sessionId)
    || !usableRecoverySessionId(sessionKey) || recordedKeys.some(value => value !== sessionKey)) {
    throw new RunRecoveryError("invalid_source");
  }
  if (sessionKey === sessionId) return sessionId;
  // BaaS puts an explicit id unchanged into chat.send.sessionKey. TaskGuard may
  // store just the UUID from a managed OpenClaw/TeClaw key, which is not that key.
  // Never synthesize a key or trust a different key from a legacy session patch.
  if (recordedKeys.length && MANAGED_SESSION_KEY.exec(sessionKey)?.[1] === sessionId) return sessionKey;
  throw new RunRecoveryError("invalid_source");
}
