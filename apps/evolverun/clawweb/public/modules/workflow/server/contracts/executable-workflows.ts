/**
 * Service and plugin contracts for the chat executable-workflow discovery API.
 *
 * The HTTP layer only resolves a verified principal. It never reads a raw
 * identity from cookies, headers, query parameters, or chat/session state.
 */
export const EXECUTABLE_WORKFLOWS_SCHEMA_VERSION = "chat-executable-workflows/v1";

/** Transport-safe command grammar for this menu; it does not define engine syntax. */
export const EXECUTABLE_WORKFLOW_COMMAND_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$/;

export function isValidExecutableWorkflowCommand(value: unknown): value is string {
  return typeof value === "string" && EXECUTABLE_WORKFLOW_COMMAND_PATTERN.test(value);
}

/** A host-verified application principal is deliberately insufficient for this API. */
export type ExecutableWorkflowPrincipal =
  | { kind: "user"; userId: string }
  | { kind: "application" };

/** Exact engine-qualified identity. The provider must preserve string values. */
export type ExecutableWorkflowBot = {
  botId: string;
  ownerId: string;
};

function isValidIdentity(value: string): boolean {
  return value.length > 0 && value.length <= 255 &&
    !/[\u0000-\u001f\u007f-\u009f\s*]/u.test(value);
}

/** A target, never a caller identity. Do not trim, case-fold or accept wildcard scopes. */
export function parseWorkflowBotRef(value: unknown): ExecutableWorkflowBot | null {
  if (typeof value !== 'string') return null;
  const [botId, ownerId, extra] = value.split(':');
  return extra === undefined && ownerId && isValidIdentity(botId) && isValidIdentity(ownerId)
    ? { botId, ownerId } : null;
}

export type ExecutableWorkflowTargetAuthorization =
  | { status: "authorized"; accessibleBots: ExecutableWorkflowBot[]; configurationVerified?: true }
  | { status: "denied" };

export type ExecutableWorkflowTargetDirectory = {
  authorizeTarget(input: {
    userId: string;
    target: ExecutableWorkflowBot;
    purpose?: 'configuration';
  }): Promise<ExecutableWorkflowTargetAuthorization>;
};

export type ExecutableWorkflowPermissionSets = {
  userWorkflowIds: string[];
  targetWorkflowIds: string[];
  /** Exact Bot + owner in the server environment, independent of execute grants. */
  disabledTargetWorkflowIds: string[];
  /** Configuration-only: effective execute + edit for both identities and a unique exact current-environment execute grant. */
  configurationWorkflowIds?: string[];
};

export type ExecutableWorkflowPermissionReader = {
  /** Batched read; SQL may only use input values as candidates, never authorization truth. */
  listExecutableSets(input: {
    userId: string;
    target: ExecutableWorkflowBot;
    accessibleBots: ExecutableWorkflowBot[];
    purpose?: "configuration";
  }): Promise<ExecutableWorkflowPermissionSets>;
};

export type ExecutableWorkflowMetadataItem = {
  workflowId: string;
  title: string;
  packId: string | null;
  updatedAt: number;
  facadeBindingCommand: string | null;
  specFacadeCommand: string | null;
};

export type ExecutableWorkflowMetadataReader = {
  listMetadata(workflowIds: string[]): Promise<ExecutableWorkflowMetadataItem[]>;
};

export type ExecutableWorkflowItem = {
  workflowId: string;
  title: string;
  packId: string | null;
  command: string;
  updatedAt: number;
};

export type ExecutableWorkflowListInput = {
  principal: ExecutableWorkflowPrincipal;
  target: ExecutableWorkflowBot;
  /** Discover only workflows eligible for configuration, including explicitly disabled bindings. */
  purpose?: "configuration";
  page: number;
  pageSize: number;
  q?: string;
};

export type ExecutableWorkflowListResult = {
  data: ExecutableWorkflowItem[];
  pagination: { page: number; pageSize: number; total: number; totalPages: number };
};

export interface ExecutableWorkflowService {
  list(input: ExecutableWorkflowListInput): Promise<ExecutableWorkflowListResult>;
}

export type ExecutableWorkflowErrorCode =
  | "USER_PRINCIPAL_REQUIRED"
  | "BOT_ACCESS_DENIED"
  | "EXECUTABLE_WORKFLOWS_UNAVAILABLE";

export class ExecutableWorkflowError extends Error {
  constructor(readonly code: ExecutableWorkflowErrorCode) {
    super(code);
    this.name = "ExecutableWorkflowError";
  }
}
