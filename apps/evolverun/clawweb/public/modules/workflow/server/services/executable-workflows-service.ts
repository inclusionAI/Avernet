/** Transport-agnostic executable-workflow discovery service. */
import {
  ExecutableWorkflowError,
  isValidExecutableWorkflowCommand,
  type ExecutableWorkflowListInput,
  type ExecutableWorkflowListResult,
  type ExecutableWorkflowMetadataItem,
  type ExecutableWorkflowMetadataReader,
  type ExecutableWorkflowPermissionReader,
  type ExecutableWorkflowService,
  type ExecutableWorkflowTargetDirectory,
} from "../contracts/executable-workflows.js";

export function createExecutableWorkflowService(deps: {
  target: ExecutableWorkflowTargetDirectory;
  permissions: ExecutableWorkflowPermissionReader;
  metadata: ExecutableWorkflowMetadataReader;
}): ExecutableWorkflowService {
  return {
    async list(input: ExecutableWorkflowListInput): Promise<ExecutableWorkflowListResult> {
      if (input.principal.kind !== "user") {
        throw new ExecutableWorkflowError("USER_PRINCIPAL_REQUIRED");
      }
      const userId = input.principal.userId;

      const authorization = await dependency(() => deps.target.authorizeTarget({
        userId,
        target: input.target,
        ...(input.purpose === 'configuration' ? { purpose: input.purpose } : {}),
      }));
      if (authorization.status !== "authorized" ||
          (input.purpose === 'configuration' && authorization.configurationVerified !== true)) {
        throw new ExecutableWorkflowError("BOT_ACCESS_DENIED");
      }

      const permissionSets = await dependency(() => deps.permissions.listExecutableSets({
        userId,
        target: input.target,
        accessibleBots: authorization.accessibleBots,
        ...(input.purpose === "configuration" ? { purpose: input.purpose } : {}),
      }));
      const userIds = new Set(permissionSets.userWorkflowIds);
      const targetIds = new Set(permissionSets.targetWorkflowIds);
      const authorizedIds = new Set([...userIds].filter(workflowId => targetIds.has(workflowId)));
      if (input.purpose === "configuration") {
        // Discovery must not advertise a workflow that lacks a configurable binding.
        if (!Array.isArray(permissionSets.configurationWorkflowIds)) {
          throw new ExecutableWorkflowError("EXECUTABLE_WORKFLOWS_UNAVAILABLE");
        }
        const configurable = new Set(permissionSets.configurationWorkflowIds);
        for (const workflowId of authorizedIds) {
          if (!configurable.has(workflowId)) authorizedIds.delete(workflowId);
        }
      } else {
        // Apply the veto after the grant union so inheritance or a wildcard cannot restore it.
        if (!Array.isArray(permissionSets.disabledTargetWorkflowIds)) {
          throw new ExecutableWorkflowError("EXECUTABLE_WORKFLOWS_UNAVAILABLE");
        }
        for (const workflowId of permissionSets.disabledTargetWorkflowIds) authorizedIds.delete(workflowId);
      }
      if (authorizedIds.size === 0) {
        return empty(input);
      }

      const metadataRows = await dependency(() => deps.metadata.listMetadata([...authorizedIds]));
      type VisibleWorkflow = ExecutableWorkflowMetadataItem & { command: string };
      const visible = new Map<string, VisibleWorkflow>();
      for (const row of metadataRows) {
        const workflowId = row.workflowId;
        if (!authorizedIds.has(workflowId) || visible.has(workflowId)) continue;
        const command = firstValidCommand([
          row.facadeBindingCommand,
          row.specFacadeCommand,
          workflowId,
        ]);
        if (!command) {
          console.warn(`[executable-workflows] ${JSON.stringify({
            event: "unsupported-command",
            workflowId,
          })}`);
          continue;
        }
        if (input.q !== undefined && input.q.length > 0
          && !workflowId.includes(input.q) && !row.title.includes(input.q)) continue;
        visible.set(workflowId, { ...row, command });
      }

      const rows = [...visible.values()].sort((left, right) =>
        right.updatedAt - left.updatedAt || (left.workflowId < right.workflowId ? -1 : left.workflowId > right.workflowId ? 1 : 0));
      const total = rows.length;
      const offset = (input.page - 1) * input.pageSize;
      const data = rows.slice(offset, offset + input.pageSize).map(row => ({
        workflowId: row.workflowId,
        title: row.title,
        packId: row.packId,
        command: row.command,
        updatedAt: row.updatedAt,
      }));
      return {
        data,
        pagination: {
          page: input.page,
          pageSize: input.pageSize,
          total,
          totalPages: total === 0 ? 0 : Math.ceil(total / input.pageSize),
        },
      };
    },
  };
}

async function dependency<T>(read: () => Promise<T>): Promise<T> {
  try {
    return await read();
  } catch (error) {
    if (error instanceof ExecutableWorkflowError) throw error;
    throw new ExecutableWorkflowError("EXECUTABLE_WORKFLOWS_UNAVAILABLE");
  }
}

function firstValidCommand(candidates: unknown[]): string | null {
  for (const candidate of candidates) {
    if (isValidExecutableWorkflowCommand(candidate)) return candidate;
  }
  return null;
}

function empty(input: ExecutableWorkflowListInput): ExecutableWorkflowListResult {
  return {
    data: [],
    pagination: { page: input.page, pageSize: input.pageSize, total: 0, totalPages: 0 },
  };
}
