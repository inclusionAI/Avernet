import { createHash } from "node:crypto";
import { comparableRequestPayload } from "../../../repositories/repair/agent-tool-call-record.js";
import { redactEvidenceValue } from "@avernet/clawweb-shared/server/services/redaction";

/** Bind retries to the actual request. Approval metadata is added by the server after hashing. */
export function recoveryToolRequest(body: Record<string, unknown>, name: string, approvedScope?: unknown) {
  return { ...redactEvidenceValue(body) as Record<string, unknown>,
    ...(name === "apply_action" && { approvedScope: redactEvidenceValue(approvedScope) }),
    requestDigest: createHash("sha256").update(comparableRequestPayload(body)).digest("hex") };
}
