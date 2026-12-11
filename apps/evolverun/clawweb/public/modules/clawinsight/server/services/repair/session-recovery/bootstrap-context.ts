import type { RecoveryRequest } from "./contracts.js";
import type { RecoveryTimelineEvent } from "./task-contracts.js";

/** Model input only. The original diagnosis remains in Task storage and user-facing audit. */
export function bootstrapRequest(request: RecoveryRequest) {
  const { diagnosis: _diagnosis, ...location } = request;
  return location;
}

export function bootstrapCreatedEvent(event: RecoveryTimelineEvent, request: RecoveryRequest): RecoveryTimelineEvent {
  if (event.kind !== "created") return event;
  return { ...event, summary: "收到会话自愈请求", payload: {
    request: bootstrapRequest(request),
    ...(event.payload.initial_intervention !== undefined ? { initial_intervention: event.payload.initial_intervention } : {}),
  } };
}
