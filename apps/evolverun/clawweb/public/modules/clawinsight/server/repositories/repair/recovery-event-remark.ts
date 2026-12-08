import { createHash } from 'node:crypto';
export function recoveryEventRemark(eventId: string): string {
  return `session-recovery-event:${createHash('sha256').update(eventId).digest('hex')}`;
}
