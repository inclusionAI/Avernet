import type { IDatabase } from '@avernet/clawweb-shared/server/db';
import { postAuthorityPredicate, type PostAuthority } from './callback-compensation-authority.js';
import type { BatchItemDto, TerminalNotifyEvent } from '../services/callback-compensation/types.js';

/** Existing tables only. No reservations, persistent progress, or audit-repair queue. */
export class CallbackCompensationRepository {
  constructor(private readonly db: IDatabase) {}

  /** Read-only last checkpoint; not a lease or distributed idempotency guarantee. */
  async current(authority: PostAuthority): Promise<boolean> {
    const predicate = postAuthorityPredicate(this.db, authority);
    const rows = await this.db.query<{ found: number }>(`SELECT 1 AS found WHERE ${predicate.sql}`, predicate.params);
    return rows.length > 0;
  }

  async recordAttempt(metadata: {
    workflowId: string; flowId: string; configId: string; configName: string; url: string; notifyEvent: TerminalNotifyEvent;
  }, item: BatchItemDto): Promise<void> {
    // URL paths/queries, signing headers, payloads and receiver content can contain secrets.
    const inserted = await this.db.exec(`INSERT INTO http_callback_logs
      (flow_id, workflow_id, config_id, config_name, callback_url, notify_event, node_id, attempt, max_attempts,
        request_body, request_headers, response_status_code, response_body, duration_ms, status, error_message,
        callback_source, gmt_create, gmt_modified)
      VALUES (?, ?, ?, ?, ?, ?, NULL, 1, 1, NULL, NULL, ?, NULL, NULL, ?, ?, 'workflow-level', ?, ?)`,
    [metadata.flowId, metadata.workflowId, metadata.configId, metadata.configName,
      new URL(metadata.url).origin, metadata.notifyEvent, item.httpStatus ?? null,
      item.state === 'received' ? 'delivered' : 'unknown', item.state === 'received' ? null : item.reason,
      this.db.dialect.now(), this.db.dialect.now()]);
    if (inserted.affectedRows !== 1) throw new Error('Callback audit insert was not confirmed');
  }
}
