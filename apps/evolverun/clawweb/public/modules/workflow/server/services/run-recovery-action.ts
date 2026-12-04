import { readResultSaveFailure } from '../repositories/result-save-failure-marker.js';
import type { FlowRunRepository, FlowRunRow, RunOriginScope } from "../repositories/flow-run-repository.js";
import type { NodeExecutionRepository } from "../repositories/node-execution-repository.js";
import type { FacadeBindingRepository } from "../repositories/facade-binding-repository.js";
import { InvalidRecoveryLaunchInput, resolveRecoveryRerunCommand } from "./rerun-command.js";

import {
  readRecoveryProvenance, requireOriginalBot, requireOriginalSession, RunRecoveryError, usableRecoverySessionId,
  RECOVERY_BOT_ID, RECOVERY_SAFE_ID, type RecoveryLifecycleStage,
} from "./run-recovery-provenance.js";

export { RunRecoveryError } from "./run-recovery-provenance.js";

export type RunRecoveryInput = { flowId: string; requestId: string } & (
  | { mode: "retry"; nodeId: string; expectedEpoch: number }
  | { mode: "rerun"; nodeId?: never }
);
export type RunRecoverySource = RunOriginScope & { flowId: string };
export type RunRecoveryPrincipal = { actorId: string; isAdmin?: boolean };
export type RunRecoveryDeliveryMode = "openclaw-message";

export type PreparedRunRecovery = Readonly<{
  flowId: string;
  workflowId: string;
  botId: string;
  requestId: string;
  lifecycleStage?: RecoveryLifecycleStage;
} & ({ mode: "retry"; nodeId: string; sessionId: string } | { mode: "rerun"; nodeId: null; sessionId: null })>;

export type RunRecoveryDispatchResult =
  | { outcome: "accepted" | "sent"; messageId: string; sessionId: string }
  | { outcome: "failed"; code: "dispatch_rejected" }
  | { outcome: "uncertain"; code: "dispatch_uncertain" };

export type RecoverySender = (input: {
  botId: string;
  lifecycleStage?: PreparedRunRecovery["lifecycleStage"];
  sessionId: string | null;
  messageId: string;
  message: string;
  retryTransientErrors: false;
  requireExplicitAcknowledgement: true;
  /** Recheck the durable claim after asynchronous transport preparation and immediately before POST. */
  authorizeSend?: () => Promise<boolean>;
}) => Promise<{ ok: boolean; messageId?: string; sessionId?: string; failureKind?: "rejected" | "uncertain" }>;

export type RunRecoveryDependencies = {
  flowRunRepo: Pick<FlowRunRepository, "findFullByFlowIdStrict"> | null;
  nodeExecRepo: Pick<NodeExecutionRepository, "findExecutionRecordsByFlowIdStrict"> | null;
  facadeRepo?: Pick<FacadeBindingRepository, "findByWorkflowId"> | null;
} & (
  | { sendIntervention: RecoverySender; resolveSender?: never; deliveryMode?: never;
      supportsFencedRetry?: (botId: string, stage: RecoveryLifecycleStage | undefined) => boolean }
  | {
    sendIntervention?: never;
    supportsFencedRetry?: never;
    /** Only a host that verifies OpenClaw and the exact session for retry may select message delivery. */
    deliveryMode?: RunRecoveryDeliveryMode;
    /** Verify the host transport and the selected retry protocol for the exact target. */
    resolveSender: (run: FlowRunRow, prepared: PreparedRunRecovery) => Promise<RecoverySender>;
  }
);

type RetrySourceBlocker = "unverified_launch" | "invalid_original_route" | "not_eligible";

export interface RunRecoveryActions {
  /** Inspect persisted retry provenance only; never resolve a sender or contact the Bot. */
  inspectRetrySource?(flowId: string, expectedScope: RunOriginScope): Promise<RetrySourceBlocker | undefined>;
  readonly deliveryMode?: RunRecoveryDeliveryMode;
  getSource(flowId: string): Promise<RunRecoverySource>;
  prepare(input: RunRecoveryInput, expectedScope?: RunOriginScope): Promise<PreparedRunRecovery>;
  dispatch(prepared: PreparedRunRecovery, authorizeSend?: () => Promise<boolean>): Promise<RunRecoveryDispatchResult>;
}

const REQUEST_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;

/** Used at the host/HTTP boundary only; a workflow grant alone is not send-as-owner authority. */
export async function canOperateRunRecovery(
  principal: RunRecoveryPrincipal,
  source: RunRecoverySource,
  permissions: { hasExecutePermission(workflowId: string, actorId: string, botId?: string): Promise<boolean> } | null,
): Promise<boolean> {
  if (!principal.actorId?.trim()) return false;
  if (principal.isAdmin === true) return true;
  const bot = RECOVERY_BOT_ID.exec(source.originBotId ?? "");
  return !!bot && bot[2] === principal.actorId
    && await permissions?.hasExecutePermission(source.workflowId, principal.actorId, bot[1]) === true;
}

async function requireRetryNode(deps: RunRecoveryDependencies, run: FlowRunRow, nodeId: string, snapshots: readonly Record<string, unknown>[]): Promise<void> {
  if (run.status !== "failed") throw new RunRecoveryError("not_eligible");
  if (!deps.nodeExecRepo) throw new RunRecoveryError("unavailable");
  const isLoopRuntimeAlias = snapshots.some(({ runtimeNodeMeta }) => runtimeNodeMeta && typeof runtimeNodeMeta === "object"
    && Object.hasOwn(runtimeNodeMeta, nodeId) && (runtimeNodeMeta as Record<string, { loopId?: unknown }>)[nodeId]?.loopId);
  if (isLoopRuntimeAlias) throw new RunRecoveryError("not_eligible");
  // A launch/admission checkpoint is not a terminal snapshot. Use the execution
  // mirror here; TaskGuard validates its native node status before admission.
  // The repository orders by started_at DESC, id DESC. A manual retry can reset
  // attempt to 1, so MAX(attempt) or filtering failed attempts first is unsafe.
  const latest = (await deps.nodeExecRepo.findExecutionRecordsByFlowIdStrict(run.flow_id))
    .find(row => row.flow_id === run.flow_id && row.node_id === nodeId);
  if (latest?.status !== "failed" || latest.workflow_id !== run.workflow_id) throw new RunRecoveryError("not_eligible");
}

/** Prepare holds an in-process capability only. Queue consumers must durably
 * fence a dispatch before calling it, and must not reschedule uncertain sends. */
export function createRunRecoveryActions(deps: RunRecoveryDependencies): RunRecoveryActions {
  const { deliveryMode } = deps;
  const preparedMessages = new WeakMap<PreparedRunRecovery, { message: string; send: RecoverySender;
    previousSessions: readonly (string | null)[]; delivery?: Promise<RunRecoveryDispatchResult> }>();
  async function load(flowId: string): Promise<FlowRunRow> {
    if (typeof flowId !== "string" || !RECOVERY_SAFE_ID.test(flowId)) throw new RunRecoveryError("bad_request");
    if (!deps.flowRunRepo) throw new RunRecoveryError("unavailable");
    const run = await deps.flowRunRepo.findFullByFlowIdStrict(flowId);
    if (run?.flow_id !== flowId) throw new RunRecoveryError("not_found");
    return run;
  }

  function assertScope(run: FlowRunRow, expectedScope?: RunOriginScope) {
    if (expectedScope && (run.workflow_id !== expectedScope.workflowId || run.origin_bot_id !== expectedScope.originBotId)) {
      throw new RunRecoveryError("forbidden");
    }
  }

  return {
    deliveryMode,
    async inspectRetrySource(flowId, expectedScope) {
      const run = await load(flowId);
      assertScope(run, expectedScope);
      if (run.status !== "failed" || readResultSaveFailure(run.result_json)) return "not_eligible";
      // Explicit null means this repository requires a verified journal, but found no valid entry.
      // Undefined is the separate public policy, which may verify historical checkpoints instead.
      if (run.recovery_launch_origin_digest === null) return "unverified_launch";
      try {
        const provenance = readRecoveryProvenance(run);
        requireOriginalBot(run, provenance);
        requireOriginalSession(run, provenance);
      } catch (error) {
        if (error instanceof RunRecoveryError) {
          if (error.code === "not_eligible") return "not_eligible";
          if (error.code === "invalid_source") return "invalid_original_route";
        }
        throw error;
      }
    },
    async getSource(flowId) {
      const run = await load(flowId);
      return { flowId, workflowId: run.workflow_id, originBotId: run.origin_bot_id };
    },
    async prepare(input, expectedScope) {
      if (typeof input.requestId !== "string" || !REQUEST_ID.test(input.requestId)) throw new RunRecoveryError("bad_request");
      const run = await load(input.flowId);
      assertScope(run, expectedScope);
      if (readResultSaveFailure(run.result_json)) throw new RunRecoveryError("not_eligible");
      const provenance = readRecoveryProvenance(run);
      const botId = requireOriginalBot(run, provenance);
      const { lifecycleStage, snapshots } = provenance;
      const base = { flowId: run.flow_id, workflowId: run.workflow_id, requestId: input.requestId, botId, lifecycleStage };
      let prepared: PreparedRunRecovery;
      let message: string;
      if (input.mode === "retry") {
        if (typeof input.nodeId !== "string" || !RECOVERY_SAFE_ID.test(input.nodeId)) throw new RunRecoveryError("bad_request");
        const sessionId = requireOriginalSession(run, provenance);
        const epoch = run.retry_epoch ?? 0;
        if (!Number.isSafeInteger(epoch) || epoch < 0 || epoch >= Number.MAX_SAFE_INTEGER || input.expectedEpoch !== epoch) {
          throw new RunRecoveryError("not_eligible");
        }
        await requireRetryNode(deps, run, input.nodeId, snapshots);
        if (!deps.resolveSender && deps.supportsFencedRetry?.(botId, lifecycleStage) !== true) throw new RunRecoveryError("retry_protocol_unavailable");
        prepared = Object.freeze({ ...base, mode: "retry", nodeId: input.nodeId, sessionId });
        message = deliveryMode === "openclaw-message"
          ? `/workflow retry --flowId ${prepared.flowId} --node ${prepared.nodeId}`
          : `/workflow retry --node ${prepared.nodeId} --flowId ${prepared.flowId} --recovery-epoch ${epoch} --reason cortex-recovery:${prepared.requestId}`;
      } else if (input.mode === "rerun" && input.nodeId === undefined) {
        try {
          message = await resolveRecoveryRerunCommand({
            workflowId: run.workflow_id, inputJson: run.input_json, paramsJson: run.params_json, triggeredBy: run.triggered_by,
            markers: { env: run.env, tag: run.tag },
            ...(deliveryMode === "openclaw-message" && { pinWorkflowId: true as const }),
            lookupBoundCommands: async () => ((await deps.facadeRepo?.findByWorkflowId(run.workflow_id)) ?? []).map(row => row.command),
          });
        } catch (error) {
          if (error instanceof InvalidRecoveryLaunchInput) throw new RunRecoveryError("invalid_source");
          throw error;
        }
        prepared = Object.freeze({ ...base, mode: "rerun", nodeId: null, sessionId: null });
      } else {
        throw new RunRecoveryError("bad_request");
      }
      const send = deps.resolveSender ? await deps.resolveSender(run, prepared) : deps.sendIntervention;
      preparedMessages.set(prepared, { message, send, previousSessions: [run.origin_session_id, run.origin_session_key] });
      return prepared;
    },
    async dispatch(prepared, authorizeSend) {
      const entry = preparedMessages.get(prepared);
      if (!entry) throw new RunRecoveryError("bad_request");
      const uncertain = { outcome: "uncertain", code: "dispatch_uncertain" } as const;
      entry.delivery ??= (async (): Promise<RunRecoveryDispatchResult> => {
        try {
          const receipt = await entry.send({
            botId: prepared.botId, lifecycleStage: prepared.lifecycleStage, sessionId: prepared.sessionId,
            messageId: prepared.requestId, message: entry.message,
            retryTransientErrors: false, requireExplicitAcknowledgement: true,
            ...(authorizeSend && { authorizeSend }),
          });
          if (receipt.ok === false && receipt.failureKind === "rejected") return { outcome: "failed", code: "dispatch_rejected" };
          if (receipt.ok !== true || receipt.messageId !== prepared.requestId || !usableRecoverySessionId(receipt.sessionId)) return uncertain;
          if (prepared.mode === "retry" && receipt.sessionId !== prepared.sessionId) return uncertain;
          if (deliveryMode === "openclaw-message" && prepared.mode === "rerun" && entry.previousSessions.includes(receipt.sessionId)) return uncertain;
          return { outcome: deliveryMode === "openclaw-message" ? "sent" : "accepted", messageId: receipt.messageId, sessionId: receipt.sessionId };
        } catch { return uncertain; }
      })();
      return entry.delivery;
    },
  };
}
