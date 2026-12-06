import type { ApprovalResolvePayload } from '@/domain/approvalWorkbench';

/** UI isolation only. Authentication and capabilities come from the session principal. */
export interface ApprovalScope {
  key: string;
  /** Selected from the accessible workspace collection, never from an approval link or filter draft. */
  workflowId: string;
  ready: boolean;
  userId?: string;
  loading?: boolean;
  error?: unknown;
  retry?: () => void;
}

export type ApprovalSubmitOutcome =
  | { status: 'submitted' }
  | { status: 'submitted-refresh-failed'; error: unknown }
  | { status: 'failed' | 'blocked' | 'stale'; error?: unknown };

export type ApprovalSubmit = (payload: ApprovalResolvePayload) => Promise<ApprovalSubmitOutcome>;
export type ApprovalOnResolved = () => void | boolean | Promise<void | boolean>;
