/** Transport-free approval workbench contracts. All normalized dates are Unix seconds. */
export type ApprovalRole = 'approver' | 'notifier';
export type ApprovalStatus = 'pending' | 'approved' | 'rejected';
export type ApprovalTab = ApprovalStatus | 'handled';
export type ApprovalPageSize = 10 | 20 | 50 | 100;
export type ApprovalDateInput = number | string;
export type ApprovalAction = 'approve' | 'reject';

export interface ApprovalFilters {
  role?: ApprovalRole;
  personalStatus?: ApprovalTab;
  workflowId?: string;
  /** Literal substring; spaces and metacharacters are significant. */
  inputKeyword?: string;
  empId?: string;
  createdFrom?: ApprovalDateInput;
  createdTo?: ApprovalDateInput;
  /** Admin-only server capability, never a client-side authorization grant. */
  scope?: 'all';
}

export interface ApprovalSearchParams extends ApprovalFilters {
  /** The server accepts every integer in [1, 100]; the UI presets are ApprovalPageSize. */
  limit?: number;
  cursor?: string;
}

export interface ApprovalInputSnapshot {
  /** null means unavailable / not authorized, not an empty object. */
  paramsJson: string | null;
  inputJson: string | null;
  inputSnapshotAt: number | null;
}

export interface ApprovalPeople {
  approverIds: string[];
  /** Preserve blank slots so name indices remain aligned with IDs. */
  approverNames: string[];
  notificationIds: string[] | null;
  notificationNames: string[] | null;
}

export interface ApprovalItem extends ApprovalPeople, ApprovalInputSnapshot {
  cardId: number;
  flowId: string;
  nodeId: string;
  workflowId: string;
  workflowTitle: string | null;
  message: string | null;
  status: ApprovalStatus;
  taskStatus: ApprovalStatus;
  personalStatus: ApprovalStatus | null;
  matchedApprovers?: Array<{ empId: string; personalStatus: ApprovalStatus }>;
  /** Only this server-issued flag represents the authenticated viewer's ability to act. */
  canAct: boolean;
  actionability: 'available' | 'unknown' | 'none';
  createdAt: number;
  approvalUrl: string;
}

export interface ApprovalPage {
  role: ApprovalRole;
  scope?: 'all';
  items: ApprovalItem[];
  nextCursor: string | null;
  page: { returned: number; hasMore: boolean; nextCursor: string | null };
}

export interface ApprovalSectionAction {
  key: string;
  label: string;
  type?: 'primary' | 'default' | 'danger';
  autoFill?: string;
}

export interface ApprovalSectionField {
  id: string;
  label: string;
  expected?: string;
  expectedLabel?: string;
  actual?: string;
  actualLabel?: string;
  actions?: ApprovalSectionAction[];
  customizable?: boolean;
  placeholder?: string;
}

export interface ApprovalSection {
  id: string;
  title: string;
  description?: string;
  style?: 'default' | 'warning' | 'info' | 'danger' | 'success';
  icon?: string;
  fields: ApprovalSectionField[];
}

export type ApprovalSelection = Record<string, Record<string, { action: string; value?: string }>>;
export type ApprovalDetailPayload = Record<string, Record<string, {
  action: string;
  actionLabel: string;
  value: string | null;
  expected: string | null;
  actual: string | null;
}>>;

export type ApprovalDisplay = Partial<Record<
  'title' | 'subtitle' | 'confirmLabel' | 'rejectLabel' | 'notePlaceholder' |
  'pendingText' | 'approvedText' | 'rejectedText' | 'footer', string
>>;

export type ApprovalJsonValue = null | boolean | number | string | ApprovalJsonValue[] | { [key: string]: ApprovalJsonValue };

export interface ApprovalDetail extends ApprovalPeople, ApprovalInputSnapshot {
  id: number;
  flowId: string;
  nodeId: string;
  workflowId: string;
  workflowTitle: string | null;
  approvalType: string | null;
  message: string | null;
  cardFields: Array<{ label: string; value: string }>;
  sections?: ApprovalSection[];
  display?: ApprovalDisplay;
  approvalPolicy: string;
  approvedBy: string[];
  rejectedBy: string[];
  status: ApprovalStatus;
  taskStatus: ApprovalStatus;
  deliveryMode: string;
  createdAt: number;
  resolvedAt: number | null;
  comment: string | null;
  note?: string | null;
  detail?: Record<string, ApprovalJsonValue>;
  runStatus: string | null;
  isApprover?: boolean;
  canAct: boolean;
}

export interface ApprovalResolvePayload {
  action: ApprovalAction;
  comment?: string;
  detail?: Record<string, ApprovalJsonValue>;
}

export interface ApprovalResolveResult {
  ok: true;
  action: ApprovalAction;
  status: ApprovalStatus;
  approvedBy: string[];
  rejectedBy: string[];
  comment?: string | null;
}

/** Existing /auth/me observation for UI identity consistency and query controls only.
 * This is not an authorization attestation; approval APIs validate their own session/rights.
 */
export interface ApprovalPrincipal {
  userId: string;
  isAdmin: boolean;
}
