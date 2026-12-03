import { createHash } from 'node:crypto';
import type { FlowRunRow } from "../repositories/flow-run-repository.js";

export type RecoveryLifecycleStage = "draft" | "verify" | "online";
export type RecoveryProvenanceRow = Pick<FlowRunRow, "workflow_id" | "parent_flow_id" | "origin_bot_id"
  | "origin_session_id" | "origin_session_key" | "launch_origin_json" | "recovery_launch_origin_digest" | "credentials_json" | "state_json" | "params_json">;

type LaunchOrigin = Readonly<{ botId: string; sessionId: string; sessionKey: string }>;

type RecoveryProvenance = Readonly<{
  credentials: Readonly<Record<string, unknown>>;
  launchOrigin: LaunchOrigin | null;
  snapshots: readonly Readonly<Record<string, unknown>>[];
  lifecycleStage: RecoveryLifecycleStage | undefined;
}>;

export function readRecoveryProvenance(run: RecoveryProvenanceRow): RecoveryProvenance {
  const credentials = run.credentials_json == null || run.credentials_json === "" ? {} : recordedObject(run.credentials_json);
  // No-column hosts require the immutable registration event. Checkpoints and
  // legacy routing updates cannot provide the initial launch authority.
  const launchOrigin = run.recovery_launch_origin_digest !== undefined ? verifyLaunchOriginDigest(run)
    : run.launch_origin_json == null ? null : readLaunchOrigin(run.launch_origin_json);
  return { credentials, launchOrigin, lifecycleStage: sourceStage(credentials), snapshots: checkpoints(run) };
}

const ERROR_MESSAGES = {
  bad_request: "Invalid recovery request",
  not_found: "Run not found",
  forbidden: "Run origin no longer matches the authorized scope",
  unavailable: "Run recovery is unavailable",
  target_unavailable: "Original Bot transport is unavailable",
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

function isRootLaunchTrigger(value: unknown): boolean {
  return value === 'workflow' || (typeof value === 'string' && /^facade:[a-z0-9_][a-z0-9_-]*$/.test(value));
}

/** Keep the legacy engine-only origin capture restricted to running launches. */
export function isRecoveryRootLaunch(run: { status: string; triggeredBy: string | null;
  parentFlowId: string | null; rootFlowId: string | null }): boolean {
  return run.parentFlowId === null && run.rootFlowId === null && run.status === 'running'
    && isRootLaunchTrigger(run.triggeredBy);
}

function hasTerminalLaunchPayload(run: {
  completed_at?: unknown; result_json?: unknown; total_duration_ms?: unknown; total_token_usage?: unknown;
  succeeded_count?: unknown; failed_count?: unknown;
}): boolean {
  return run.completed_at != null || run.result_json != null || run.total_duration_ms != null || run.total_token_usage != null
    || (run.succeeded_count !== undefined && run.succeeded_count !== 0)
    || (run.failed_count !== undefined && run.failed_count !== 0);
}

function hasInitialCheckpoint(state: string | null): boolean {
  if (state === null) return true; // TaskGuard may not send a launch checkpoint.
  try {
    const checkpoint = recordedObject(state);
    return (checkpoint.retryEpoch === undefined || checkpoint.retryEpoch === 0)
      && (checkpoint.recoveryEpoch === undefined || checkpoint.recoveryEpoch === 0);
  } catch { return false; }
}

/** Gate the device verifier only after a new, direct engine insert, never on replay or update. */
export function shouldObserveRecoveryLaunch(registration: Record<string, unknown>, row: FlowRunRow | null): row is FlowRunRow {
  return row !== null && Object.hasOwn(registration, 'recovery_launch_proof') && registration.recovery_launch_proof != null
    && (row.status === 'pending' || row.status === 'running') && row.status === registration.status
    && row.flow_id === registration.flow_id && row.workflow_id === registration.workflow_id
    && row.triggered_by === registration.triggered_by && isRootLaunchTrigger(row.triggered_by)
    && row.parent_flow_id === null && row.root_flow_id === null
    && registration.parent_flow_id == null && registration.root_flow_id == null
    && row.retry_epoch === 0 && (registration.retry_epoch === undefined || registration.retry_epoch === 0)
    && !hasTerminalLaunchPayload(registration) && !hasTerminalLaunchPayload(row)
    && row.state_json === (registration.state_json ?? null) && hasInitialCheckpoint(row.state_json);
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
