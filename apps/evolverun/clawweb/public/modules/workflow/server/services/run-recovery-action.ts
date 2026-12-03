import { randomUUID } from "node:crypto";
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

export type PreparedRunRecovery = Readonly<{
  flowId: string;
  workflowId: string;
  botId: string;
  requestId: string;
  lifecycleStage?: RecoveryLifecycleStage;
} & ({ mode: "retry"; nodeId: string; sessionId: string } | { mode: "rerun"; nodeId: null; sessionId: null })>;

export type RunRecoveryDispatchResult =
  | { outcome: "accepted"; messageId: string; sessionId: string }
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
  | { sendIntervention: RecoverySender; resolveSender?: never;
      supportsFencedRetry?: (botId: string, stage: RecoveryLifecycleStage | undefined) => boolean }
  | {
    sendIntervention?: never;
    supportsFencedRetry?: never;
    /** Verify transport and fenced retry for the exact target. Resolution only reads;
     * it is also used by capability checks that discard the returned sender. */
    resolveSender: (run: FlowRunRow, prepared: PreparedRunRecovery) => Promise<RecoverySender>;
  }
);

type CapabilityReason = Exclude<RunRecoveryError["code"], "bad_request" | "not_found"> | "launch_unverified";
type UnavailableAction = { allowed: false; reason: CapabilityReason };
export type RunRecoveryCapabilities = {
  flowId: string;
  rerun: { allowed: true } | UnavailableAction;
  retry: { allowed: true; failedNodeIds: string[]; expectedEpoch: number } | UnavailableAction;
};

export interface RunRecoveryActions {
  getSource(flowId: string): Promise<RunRecoverySource>;
  prepare(input: RunRecoveryInput, expectedScope?: RunOriginScope): Promise<PreparedRunRecovery>;
  /** Hosts without the read-only verifier leave GET unavailable. */
  getCapabilities?(flowId: string, expectedScope: RunOriginScope): Promise<RunRecoveryCapabilities>;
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

async function findFailedRetryNodes(deps: RunRecoveryDependencies, run: FlowRunRow,
  snapshots: readonly Record<string, unknown>[]): Promise<string[]> {
  if (run.status !== "failed") throw new RunRecoveryError("not_eligible");
  if (!deps.nodeExecRepo) throw new RunRecoveryError("unavailable");
  // The repository orders by started_at DESC, id DESC. A manual retry can reset
  // attempt to 1; filtering by status before selecting the latest is unsafe.
  const seen = new Set<string>();
  const failed: string[] = [];
  for (const row of await deps.nodeExecRepo.findExecutionRecordsByFlowIdStrict(run.flow_id)) {
    const nodeId = row.node_id;
    if (row.flow_id !== run.flow_id || typeof nodeId !== "string" || seen.has(nodeId)) continue;
    seen.add(nodeId);
    if (row.workflow_id !== run.workflow_id || row.status !== "failed" || !RECOVERY_SAFE_ID.test(nodeId)) continue;
    const isLoopRuntimeAlias = snapshots.some(({ runtimeNodeMeta }) => runtimeNodeMeta && typeof runtimeNodeMeta === "object"
      && Object.hasOwn(runtimeNodeMeta, nodeId) && (runtimeNodeMeta as Record<string, { loopId?: unknown }>)[nodeId]?.loopId);
    if (!isLoopRuntimeAlias) failed.push(nodeId);
  }
  return failed;
}

function denied(error: unknown, run: FlowRunRow): UnavailableAction {
  if (!(error instanceof RunRecoveryError)) {
    console.warn("[run-recovery-action] capability check unavailable");
    return { allowed: false, reason: "unavailable" };
  }
  const { code } = error;
  if (code === "bad_request" || code === "not_found") throw error;
  return { allowed: false, reason: code === "invalid_source" && run.recovery_launch_origin_digest === null ? "launch_unverified" : code };
}

/** Prepare holds an in-process capability only. Queue consumers must durably
 * fence a dispatch before calling it, and must not reschedule uncertain sends. */
export function createRunRecoveryActions(deps: RunRecoveryDependencies): RunRecoveryActions & Required<Pick<RunRecoveryActions, "getCapabilities">> {
  const preparedMessages = new WeakMap<PreparedRunRecovery, { message: string; send: RecoverySender; delivery?: Promise<RunRecoveryDispatchResult> }>();
  async function load(flowId: string): Promise<FlowRunRow> {
    if (typeof flowId !== "string" || !RECOVERY_SAFE_ID.test(flowId)) throw new RunRecoveryError("bad_request");
    if (!deps.flowRunRepo) throw new RunRecoveryError("unavailable");
    const run = await deps.flowRunRepo.findFullByFlowIdStrict(flowId);
    if (run?.flow_id !== flowId) throw new RunRecoveryError("not_found");
    return run;
  }

  async function loadAuthorized(flowId: string, expectedScope?: RunOriginScope) {
    const run = await load(flowId);
    if (expectedScope && (run.workflow_id !== expectedScope.workflowId || run.origin_bot_id !== expectedScope.originBotId)) {
      throw new RunRecoveryError("forbidden");
    }
    return run;
  }

  function readSource(run: FlowRunRow, requestId: string) {
    if (readResultSaveFailure(run.result_json)) throw new RunRecoveryError("not_eligible");
    const provenance = readRecoveryProvenance(run);
    const botId = requireOriginalBot(run, provenance);
    return { provenance, base: { flowId: run.flow_id, workflowId: run.workflow_id, requestId, botId,
      lifecycleStage: provenance.lifecycleStage } };
  }

  async function checkRetry(run: FlowRunRow, { provenance, base }: ReturnType<typeof readSource>,
    input?: { nodeId: string; expectedEpoch: number }) {
    if (input && (typeof input.nodeId !== "string" || !RECOVERY_SAFE_ID.test(input.nodeId))) throw new RunRecoveryError("bad_request");
    const sessionId = requireOriginalSession(run, provenance);
    const epoch = run.retry_epoch ?? 0;
    if (!Number.isSafeInteger(epoch) || epoch < 0 || epoch >= Number.MAX_SAFE_INTEGER || (input && input.expectedEpoch !== epoch)) {
      throw new RunRecoveryError("not_eligible");
    }
    const failedNodeIds = await findFailedRetryNodes(deps, run, provenance.snapshots);
    const nodeId = input?.nodeId ?? failedNodeIds[0];
    if (!nodeId || !failedNodeIds.includes(nodeId)) throw new RunRecoveryError("not_eligible");
    if (!deps.resolveSender && deps.supportsFencedRetry?.(base.botId, base.lifecycleStage) !== true) {
      throw new RunRecoveryError("retry_protocol_unavailable");
    }
    const prepared = Object.freeze({ ...base, mode: "retry" as const, nodeId, sessionId });
    return { prepared, epoch, failedNodeIds };
  }

  async function checkRerun(run: FlowRunRow, { base }: ReturnType<typeof readSource>) {
    try {
      const message = await resolveRecoveryRerunCommand({
        workflowId: run.workflow_id, inputJson: run.input_json, paramsJson: run.params_json, triggeredBy: run.triggered_by,
        markers: { env: run.env, tag: run.tag },
        lookupBoundCommands: async () => ((await deps.facadeRepo?.findByWorkflowId(run.workflow_id)) ?? []).map(row => row.command),
      });
      return { prepared: Object.freeze({ ...base, mode: "rerun" as const, nodeId: null, sessionId: null }), message };
    } catch (error) {
      if (error instanceof InvalidRecoveryLaunchInput) throw new RunRecoveryError("invalid_source");
      throw error;
    }
  }

  async function resolveSender(run: FlowRunRow, prepared: PreparedRunRecovery) {
    return deps.resolveSender ? await deps.resolveSender(run, prepared) : deps.sendIntervention;
  }

  return {
    async getSource(flowId) {
      const run = await load(flowId);
      return { flowId, workflowId: run.workflow_id, originBotId: run.origin_bot_id };
    },
    async getCapabilities(flowId, expectedScope) {
      const run = await loadAuthorized(flowId, expectedScope);
      let source: ReturnType<typeof readSource>;
      try { source = readSource(run, randomUUID()); }
      catch (error) {
        const decision = denied(error, run);
        return { flowId, rerun: decision, retry: decision };
      }
      async function rerun(): Promise<RunRecoveryCapabilities["rerun"]> {
        try {
          const { prepared } = await checkRerun(run, source);
          await resolveSender(run, prepared);
          return { allowed: true };
        } catch (error) { return denied(error, run); }
      }
      async function retry(): Promise<RunRecoveryCapabilities["retry"]> {
        try {
          const { prepared, epoch, failedNodeIds } = await checkRetry(run, source);
          // The transport is scoped to the original Bot, stage and session,
          // not to an individual node. Never store or call the returned sender.
          await resolveSender(run, prepared);
          return { allowed: true, failedNodeIds, expectedEpoch: epoch };
        } catch (error) { return denied(error, run); }
      }
      const [rerunDecision, retryDecision] = await Promise.all([rerun(), retry()]);
      return { flowId, rerun: rerunDecision, retry: retryDecision };
    },
    async prepare(input, expectedScope) {
      if (typeof input.requestId !== "string" || !REQUEST_ID.test(input.requestId)) throw new RunRecoveryError("bad_request");
      const run = await loadAuthorized(input.flowId, expectedScope);
      const source = readSource(run, input.requestId);
      let prepared: PreparedRunRecovery;
      let message: string;
      if (input.mode === "retry") {
        const retry = await checkRetry(run, source, input);
        prepared = retry.prepared;
        message = `/workflow retry --node ${prepared.nodeId} --flowId ${prepared.flowId} --recovery-epoch ${retry.epoch} --reason cortex-recovery:${prepared.requestId}`;
      } else if (input.mode === "rerun" && input.nodeId === undefined) {
        ({ prepared, message } = await checkRerun(run, source));
      } else {
        throw new RunRecoveryError("bad_request");
      }
      const send = await resolveSender(run, prepared);
      preparedMessages.set(prepared, { message, send });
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
          return { outcome: "accepted", messageId: receipt.messageId, sessionId: receipt.sessionId };
        } catch { return uncertain; }
      })();
      return entry.delivery;
    },
  };
}
