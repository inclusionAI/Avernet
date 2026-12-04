import type { RunViewScope } from '@avernet/clawweb-shared/server/services/run-view-permissions';
import type { AbnormalRunCursor, AbnormalRunItem } from '../../shared/abnormal-runs.js';

export type AbnormalRunQuery = {
  workflowId: string;
  scope: Exclude<RunViewScope, 'deny'>;
  observedAt: number;
  limit: number;
  cursor: AbnormalRunCursor | null;
  query: string;
};

export type AbnormalRunPage = { items: AbnormalRunItem[]; nextCursor: AbnormalRunCursor | null };

/** Service API used by ClawWeb after resolving the authenticated caller's run scope. */
export interface AbnormalRunReader {
  list(query: AbnormalRunQuery & { thresholdSeconds: number }): Promise<AbnormalRunPage>;
}
