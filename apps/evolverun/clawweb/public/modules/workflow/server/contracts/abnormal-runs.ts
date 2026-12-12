import type { RunViewScope } from '@avernet/clawweb-shared/server/services/run-view-permissions';
import type { AbnormalRunCursor, AbnormalRunItem, AbnormalRunKind } from '../../shared/abnormal-runs.js';

export type AbnormalRunQuery = {
  workflowId: string;
  scope: Exclude<RunViewScope, 'deny'>;
  observedAt: number;
  limit: number;
  cursor: AbnormalRunCursor | null;
  query: string;
  /** Absent for the original node-only request. */
  kind?: AbnormalRunKind;
  flowThresholdSeconds?: number;
};

export type AbnormalRunPage = { items: AbnormalRunItem[]; nextCursor: AbnormalRunCursor | null };

/** Service API used by ClawWeb after resolving the authenticated caller's run scope. */
export interface AbnormalRunReader {
  list(query: AbnormalRunQuery & { thresholdSeconds: number }): Promise<AbnormalRunPage>;
}
