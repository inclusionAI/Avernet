import type { RetryRequestIdentity } from './audited-retry.js';

export type RetryAuditProducerScope = RetryRequestIdentity & Readonly<{ producerId: string }>;
export type AuthorizedRetryAuditProducer = RetryAuditProducerScope & Readonly<{ engineId: string }>;
export type RetryAuditProducerReceipt = Readonly<{ producerId: string; durableThrough: number }>;
export type RetryAuditEventReceipt = RetryAuditProducerReceipt & Readonly<{
  durable: true;
  producerSeq: number;
  eventId: string;
}>;

/** Only non-authoritative preparation observations use this port. Neither run
 * status, node lifecycle, nor a terminal retry outcome is writable here. */
export interface RetryAuditIngestion {
  register(input: AuthorizedRetryAuditProducer): Promise<RetryAuditProducerReceipt>;
  ingest(input: AuthorizedRetryAuditProducer, event: unknown): Promise<RetryAuditEventReceipt>;
}
