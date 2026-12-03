import type { RecoveryTaskDuplicate } from './task-contracts.js';

/** Keep the existing trace/fault-hint compatibility and simulation digest checks. */
export function sameRecoveryCreation(stored: RecoveryTaskDuplicate, incoming: RecoveryTaskDuplicate): boolean {
  const { trace_id: storedTrace, fault_at_ms: storedFaultAt, ...storedRequest } = stored.request;
  const { trace_id: incomingTrace, fault_at_ms: incomingFaultAt, ...incomingRequest } = incoming.request;
  return (!storedTrace || !incomingTrace || storedTrace === incomingTrace)
    && (storedFaultAt === undefined || incomingFaultAt === undefined || storedFaultAt === incomingFaultAt)
    && JSON.stringify(storedRequest) === JSON.stringify(incomingRequest)
    && stored.simulation?.inputDigest === incoming.simulation?.inputDigest;
}
