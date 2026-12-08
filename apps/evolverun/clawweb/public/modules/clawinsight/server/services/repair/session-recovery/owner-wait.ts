/** A wait starts once when its pending permission request or approval is persisted. */
export const RECOVERY_OWNER_WAIT_MS = 24 * 60 * 60 * 1000;

/** Durable work for updating an existing permission card after its wait expires. */
export type RecoveryOwnerCardExpiryUpdate = {
  requestId: string;
  attempts: number;
  nextAttemptAt: number;
};
