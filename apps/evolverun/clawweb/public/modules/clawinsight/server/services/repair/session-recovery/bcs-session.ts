import type { BotTarget } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { RecoveryStoredTask } from "./task-contracts.js";

export function supportsBcsLookup(task: RecoveryStoredTask) {
  return task.request.target.engine === "OC" && !task.request.target.runtime_identity
    && !task.simulation && !task.execution?.effectRecheck;
}

export type BcsSession = { type: "group"; groupId: string }
  | { type: "direct_a2a"; fromBot: string; toBot: string; friends: boolean };
export type BcsSessionLookup = (target: BotTarget, sessionId: string) => Promise<BcsSession | undefined>;

function object(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

// Only structured send arguments from this execution's bound session are evidence.
// The channel routing prefix does not establish the conversation type.
function sentTo(receipts: unknown[], key: string) {
  return receipts.some(receipt => [object(receipt).messages, object(receipt).failure_context].some(page =>
    Array.isArray(page) && page.some(item => {
      const record = object(object(item).record);
      const message = object(record.message);
      return message.role === "assistant" && Array.isArray(message.content) && message.content.some(part => {
        const call = object(part);
        return call.type === "toolCall" && call.name === "sessions_send" && object(call.arguments).sessionKey === key;
      });
    })));
}

export async function inspectBcsSession(body: Record<string, unknown>, receipts: unknown[], target: BotTarget,
  lookup: BcsSessionLookup | undefined) {
  const key = typeof body.sessionKey === "string" ? body.sessionKey : "";
  const id = /^agent:[A-Za-z0-9_-]+:bcs:group:([A-Za-z0-9_.:-]{1,128})$/u.exec(key)?.[1];
  if (!lookup || !id || !sentTo(receipts, key)
      || Object.keys(body).some(k => !["operation", "clientRequestId", "purpose", "sessionKey"].includes(k))) {
    return { status: "failed", error: "bcs_original_target_unresolved" };
  }
  try {
    const session = await lookup(target, id);
    return session ? { sessionId: id, session } : { status: "unknown" };
  } catch {
    return { status: "failed", error: "bcs_lookup_unavailable" };
  }
}
