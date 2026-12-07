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

export type ExecutableWorkflowTargetAuthorization =
  | { status: "authorized"; accessibleBots: ExecutableWorkflowBot[] }
  | { status: "denied" };

export type ExecutableWorkflowTargetDirectory = {
  authorizeTarget(input: {
    userId: string;
    target: ExecutableWorkflowBot;
  }): Promise<ExecutableWorkflowTargetAuthorization>;
};

export type ExecutableWorkflowPermissionSets = {
  userWorkflowIds: string[];
  targetWorkflowIds: string[];
};

export type ExecutableWorkflowPermissionReader = {
  /** Batched read; SQL may only use input values as candidates, never authorization truth. */
  listExecutableSets(input: {
    userId: string;
    target: ExecutableWorkflowBot;
    accessibleBots: ExecutableWorkflowBot[];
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
