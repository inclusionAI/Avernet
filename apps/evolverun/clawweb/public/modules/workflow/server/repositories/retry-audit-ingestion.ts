import { createHash } from 'node:crypto';
import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { hasRetryAuditProducerSchema } from '@avernet/clawweb-shared/server/schema-retry-audit-producers';
import { AuditedRetryError } from '../contracts/audited-retry.js';
import type { AuthorizedRetryAuditProducer, RetryAuditEventReceipt, RetryAuditIngestion,
  RetryAuditProducerReceipt } from '../contracts/retry-audit-ingestion.js';
import { appendRetryAudit, findRetryAuditEvent, matchesPersistedRetryObservation, RetryAuditConflictError } from './retry-audit-repository.js';
import { parseRetryAuditObservation, validateRetryAuditProducer } from './retry-audit-observation.js';

type ProducerRow = { producer_id: string; owner_fingerprint: string; durable_through: number | string };
type RequestRow = { request_id: string; flow_id: string; node_id: string; status: string; request_fingerprint: string | null };
const hash = (value: unknown) => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const lock = (tx: IDatabase) => tx.dialect.driver === 'mysql2' ? ' FOR UPDATE' : '';

function expectOne(rows: number): void {
  if (rows !== 1) throw new Error('Retry audit producer transaction expected to persist one row');
}

async function producerWatermark(tx: IDatabase, input: AuthorizedRetryAuditProducer, owner: string): Promise<number> {
  const [producer] = await tx.query<ProducerRow>(`SELECT producer_id, owner_fingerprint, durable_through
    FROM retry_audit_producers WHERE producer_id = ?${lock(tx)}`, [input.producerId]);
  if (!producer) throw new AuditedRetryError('producer_not_found');
  if (producer.producer_id !== input.producerId || producer.owner_fingerprint !== owner) throw new AuditedRetryError('producer_conflict');
  const watermark = Number(producer.durable_through);
  if (!Number.isSafeInteger(watermark) || watermark < 0) throw new Error('Invalid persisted retry audit watermark');
  return watermark;
}

async function lockRequest(tx: IDatabase, input: AuthorizedRetryAuditProducer): Promise<RequestRow> {
  const [row] = await tx.query<RequestRow>(`SELECT request_id, flow_id, node_id, status, request_fingerprint
    FROM flow_retry_requests WHERE request_id = ?${lock(tx)}`, [input.retryId]);
  if (!row || row.request_id !== input.retryId || row.flow_id !== input.flowId || !row.request_fingerprint
    || (row.status !== 'v2_managed' && row.status !== 'v2_rejected')) throw new AuditedRetryError('retry_not_found');
  return row;
}

/** Lock producer before request on every path: the outbox sequence is shared
 * by all retries on a producer, whereas retry_seq belongs to one request. */
export class SqlRetryAuditIngestion implements RetryAuditIngestion {
  private constructor(private readonly db: IDatabase) {}

  /** Provision explicitly; ordinary startup never calls this schema probe. */
  static async create(db: IDatabase): Promise<SqlRetryAuditIngestion> {
    if (!await hasRetryAuditProducerSchema(db)) throw new Error('Retry audit producer schema is not ready');
    return new SqlRetryAuditIngestion(db);
  }

  async register(input: AuthorizedRetryAuditProducer): Promise<RetryAuditProducerReceipt> {
    validateRetryAuditProducer(input);
    const owner = hash(['retry-audit-producer-owner', input.engineId]);
    return this.db.transaction(async tx => {
      // Serialize concurrent registration without replacing the original owner
      // or using INSERT IGNORE (which can also suppress real write errors).
      const conflict = tx.dbType === 'sqlite' ? 'ON CONFLICT (producer_id) DO NOTHING' : 'ON DUPLICATE KEY UPDATE producer_id = producer_id';
      await tx.exec(`INSERT INTO retry_audit_producers (producer_id, owner_fingerprint, durable_through)
        VALUES (?, ?, 0) ${conflict}`, [input.producerId, owner]);
      const durableThrough = await producerWatermark(tx, input, owner);
      await lockRequest(tx, input);
      return { producerId: input.producerId, durableThrough };
    });
  }

  async ingest(input: AuthorizedRetryAuditProducer, raw: unknown): Promise<RetryAuditEventReceipt> {
    validateRetryAuditProducer(input);
    const event = parseRetryAuditObservation(input, raw);
    const fingerprint = hash(event);
    const { producerId, producerSeq, eventId } = event;
    const owner = hash(['retry-audit-producer-owner', input.engineId]);
    return this.db.transaction(async tx => {
      const watermark = await producerWatermark(tx, input, owner);
      const request = await lockRequest(tx, input);
      if (event.details.nodeId !== undefined && event.details.nodeId !== request.node_id) throw new AuditedRetryError('invalid_request');
      const log = { ...event, nodeId: request.node_id, timestamp: event.occurredAtMs,
        message: event.eventType === 'retry_prepared' ? 'Retry preparation observed' : 'Retry preparation failure observed',
        details: { ...event.details, producerId, producerSeq, logicalId: event.logicalId } };
      const receipt = { durable: true as const, producerId, producerSeq, eventId };
      if (producerSeq <= watermark) {
        const [saved] = await tx.query<{ event_fingerprint: string }>(`SELECT event_fingerprint FROM retry_audit_producer_receipts
          WHERE producer_id = ? AND producer_seq = ?${lock(tx)}`, [producerId, producerSeq]);
        if (!saved) throw new Error('Retry audit watermark without event receipt');
        if (saved.event_fingerprint !== fingerprint) throw new AuditedRetryError('event_conflict');
        const row = await findRetryAuditEvent(tx, log, true);
        if (!row) throw new Error('Retry audit receipt without run log');
        if (!matchesPersistedRetryObservation(row, log)) throw new Error('Retry audit receipt does not match run log');
        return { ...receipt, durableThrough: watermark };
      }
      if (producerSeq !== watermark + 1) throw new AuditedRetryError('sequence_gap');
      try {
        const stored = await appendRetryAudit(tx, log);
        if (!stored.inserted || stored.eventId !== eventId) throw new AuditedRetryError('event_conflict');
      } catch (error) {
        if (error instanceof RetryAuditConflictError) throw new AuditedRetryError('event_conflict');
        throw error;
      }
      expectOne((await tx.exec(`INSERT INTO retry_audit_producer_receipts (producer_id, producer_seq, event_fingerprint)
        VALUES (?, ?, ?)`, [producerId, producerSeq, fingerprint])).affectedRows);
      expectOne((await tx.exec(`UPDATE retry_audit_producers SET durable_through = ? WHERE producer_id = ? AND durable_through = ?`,
        [producerSeq, producerId, watermark])).affectedRows);
      return { ...receipt, durableThrough: producerSeq };
    });
  }
}
