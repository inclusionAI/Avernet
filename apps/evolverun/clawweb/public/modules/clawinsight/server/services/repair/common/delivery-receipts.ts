import { containsSecret, redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import type { ExecutionTask } from "./execution-contracts.js";
/** Only an active or possibly delivered attempt reserves this feedback's message. */
export function ownerContinuationState(requestId: string, attempt: { request?: unknown; result?: unknown; status?: unknown }) {
  const request = attempt.request as { owner_request_id?: unknown } | undefined;
  const receipt = attempt.result as { owner_request_id?: unknown; status?: unknown } | undefined;
  const storedId = receipt?.owner_request_id ?? request?.owner_request_id;
  // In-flight requests and older receipts may have passed through PII redaction.
  if (typeof storedId !== "string" || (storedId !== requestId && storedId !== redactPersistableText(requestId))) return;
  if (attempt.status === "pending" || attempt.status === "executing" || attempt.status === "unknown") return attempt.status;
  if (attempt.status === "succeeded" && receipt?.status === "accepted") return "accepted";
}

export function hasAssessmentDelivery(task: Pick<ExecutionTask, "ownerRequest" | "delivery" | "timeline">): boolean {
  const ownerRequest = task.ownerRequest;
  if (ownerRequest?.status !== "confirmed") return task.delivery?.delivery.status === "accepted" || task.delivery?.delivery.status === "unknown";
  return task.timeline.some(event => {
    if (event.kind !== "operation") return false;
    const state = ownerContinuationState(ownerRequest.requestId, event.payload);
    return state === "accepted" || state === "unknown";
  });
}

/** A read receipt supports investigation; it is not itself proof of missing permission. */
