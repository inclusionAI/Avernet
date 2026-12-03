import type { FlowState } from "../types.js";
import { readFlowId } from "../flow-record.js";
import { stateAttemptEpoch } from "../db/repositories/retry-epoch.js";

/** Verify the original runtime checkpoint, not a target looked up or promoted later. */
export function assertRecoveryRetryCheckpoint(
  flow: Record<string, unknown>, state: FlowState, sessionKey: string,
  request: { flowId: string; nodeId: string; expectedEpoch: number },
): void {
  if (readFlowId(flow) !== request.flowId || !sessionKey || state.originSessionKey !== sessionKey) {
    throw new Error("Recovery retry requires the original flow and session");
  }
  if (stateAttemptEpoch(state) !== request.expectedEpoch) {
    throw new Error("Recovery retry epoch does not match the runtime checkpoint");
  }
  if ((flow.status ?? flow.flow_status) !== "failed" || !Object.hasOwn(state.nodeStates, request.nodeId)
      || state.nodeStates[request.nodeId]?.status !== "failed") {
    throw new Error("Recovery retry requires a failed flow and failed node");
  }
  if (["fanoutOrigin", "_fanoutIdentity", "_fanoutRevision"].some(marker => Object.hasOwn(state, marker))) {
    throw new Error("Recovery retry does not support managed fanout runs");
  }
  if (state.runtimeNodeMeta && Object.hasOwn(state.runtimeNodeMeta, request.nodeId)) {
    throw new Error("Recovery retry does not support loop runtime node aliases");
  }
}
