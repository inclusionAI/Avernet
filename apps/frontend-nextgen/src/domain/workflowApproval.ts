/** Public workflow approval routes return bare JSON, not a Backend envelope. */
export type WorkflowApprovalStatus = 'pending' | 'approved' | 'rejected';
export type WorkflowApprovalAction = 'approve' | 'reject';
export type WorkflowApprovalPolicy = 'any' | 'all' | 'majority';

export type WorkflowApprovalDisplay = Partial<
  Record<
    | 'title'
    | 'subtitle'
    | 'confirmLabel'
    | 'rejectLabel'
    | 'notePlaceholder'
    | 'pendingText'
    | 'approvedText'
    | 'rejectedText'
    | 'footer',
    string
  >
>;

export interface WorkflowApprovalField {
  label: string;
  value: string;
}

export interface WorkflowApprovalSectionAction {
  key: string;
  label: string;
  type?: 'primary' | 'default' | 'danger';
  autoFill?: string;
}

export interface WorkflowApprovalSectionField {
  id: string;
  label: string;
  expected?: string;
  expectedLabel?: string;
  actual?: string;
  actualLabel?: string;
  actions?: WorkflowApprovalSectionAction[];
  customizable?: boolean;
  placeholder?: string;
}

export interface WorkflowApprovalSection {
  id: string;
  title: string;
  description?: string;
  style?: 'default' | 'warning' | 'info' | 'danger' | 'success';
  icon?: string;
  /** Validated fields; the route's legacy `items` shape is normalized here too. */
  fields: WorkflowApprovalSectionField[];
  items?: WorkflowApprovalSectionField[];
}

export interface WorkflowApprovalApprover {
  id: string;
  name: string;
}

/** Vote projection only: the route does not expose per-person opinion text. */
export interface WorkflowApprovalOpinion {
  userId: string;
  action: WorkflowApprovalAction;
}

export interface WorkflowApprovalDetail {
  id: number;
  flowId: string;
  nodeId: string;
  workflowId: string;
  workflowTitle: string | null;
  approvalType: string | null;
  message: string | null;
  cardFields: WorkflowApprovalField[];
  sections?: WorkflowApprovalSection[];
  display?: WorkflowApprovalDisplay;
  approverIds: string[];
  approverNames: string[];
  approvalPolicy: WorkflowApprovalPolicy;
  approvedBy: string[];
  rejectedBy: string[];
  status: WorkflowApprovalStatus;
  deliveryMode: string;
  /** Unix seconds, matching approval_cards.created_at/resolved_at. */
  createdAt: number;
  resolvedAt: number | null;
  /** Untrusted empId-query hint, NOT authorization; normally false without a query. */
  isApprover: boolean;
  comment?: string | null;
  note?: string | null;
  detail?: Record<string, unknown>;
  /** Aliases derived only from the validated formal response, never chat content. */
  title: string;
  fields: WorkflowApprovalField[];
  approvers: WorkflowApprovalApprover[];
  policy: WorkflowApprovalPolicy;
  opinions: WorkflowApprovalOpinion[];
}

export interface ResolveWorkflowApprovalInput {
  action: WorkflowApprovalAction;
  comment?: string;
  detail?: Record<string, unknown>;
}

export interface WorkflowApprovalResolution {
  ok: true;
  action: WorkflowApprovalAction;
  /** `ok` records a vote; it does NOT imply terminal approval under all/majority. */
  status: WorkflowApprovalStatus;
  approvedBy: string[];
  rejectedBy: string[];
  comment: string | null;
}
