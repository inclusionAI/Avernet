import type { RecoveryTaskDuplicate } from './task-contracts.js';

/** Keep the existing diagnostic-hint compatibility and simulation digest checks. */
export function sameRecoveryCreation(stored: RecoveryTaskDuplicate, incoming: RecoveryTaskDuplicate): boolean {
  if (stored.request.ticket || incoming.request.ticket) {
    if (stored.request.ticket?.inputDigest) return stored.request.ticket.inputDigest === incoming.request.ticket?.inputDigest
      && stored.request.ticket.caller === incoming.request.ticket.caller && stored.request.event_id === incoming.request.event_id;
    return !!stored.request.ticket && !!incoming.request.ticket
      && JSON.stringify(stored.request) === JSON.stringify(incoming.request);
  }
  const { trace_id: storedTrace, fault_at_ms: storedFaultAt, diagnosed_at_ms: storedDiagnosedAt, ...storedRequest } = stored.request;
  const { trace_id: incomingTrace, fault_at_ms: incomingFaultAt, diagnosed_at_ms: incomingDiagnosedAt, ...incomingRequest } = incoming.request;
  return (!storedTrace || !incomingTrace || storedTrace === incomingTrace)
    && (storedFaultAt === undefined || incomingFaultAt === undefined || storedFaultAt === incomingFaultAt)
    && (storedDiagnosedAt === undefined || incomingDiagnosedAt === undefined || storedDiagnosedAt === incomingDiagnosedAt)
    && JSON.stringify(storedRequest) === JSON.stringify(incomingRequest)
    && stored.simulation?.inputDigest === incoming.simulation?.inputDigest;
}
