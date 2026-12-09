/**
 * Contract parsing for GET /api/workflows/executable.
 *
 * The browser cannot trust the JSON shape merely because HTTP status is 2xx.
 * Every field consumed by the chat menu is validated here; malformed data throws
 * instead of degrading to an empty list.
 */
export const EXECUTABLE_WORKFLOWS_SCHEMA_VERSION = 'chat-executable-workflows/v1';
export const MAX_EXECUTABLE_WORKFLOW_QUERY_LENGTH = 200;
export const WORKFLOW_COMMAND_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$/;

export interface ExecutableWorkflowListItem {
  workflowId: string;
  title: string;
  packId: string | null;
  command: string;
  updatedAt: number;
}

export interface ExecutableWorkflowPagination {
  page: number;
  pageSize: number;
  total: number;
  totalPages: number;
}

export interface ExecutableWorkflowPage {
  data: ExecutableWorkflowListItem[];
  pagination: ExecutableWorkflowPagination;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function requiredString(value: unknown, field: string): string {
  if (typeof value !== 'string' || value.length === 0) {
    throw new Error(`工作流接口响应缺少有效字段 ${field}`);
  }
  return value;
}

function requiredCommand(value: unknown): string {
  const command = requiredString(value, 'command');
  if (!WORKFLOW_COMMAND_PATTERN.test(command)) {
    throw new Error('工作流命令格式无效');
  }
  return command;
}

function packId(value: unknown): string | null {
  if (value === null) return null;
  return requiredString(value, 'packId');
}

function updatedAt(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) {
    throw new Error('工作流接口响应缺少有效更新时间');
  }
  return value;
}

function boundedInteger(value: unknown, field: string, minimum: number): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < minimum) {
    throw new Error(`工作流接口分页字段 ${field} 无效`);
  }
  return value;
}

export function parseExecutableWorkflowPage(value: unknown): ExecutableWorkflowPage {
  if (!isRecord(value) || value.schemaVersion !== EXECUTABLE_WORKFLOWS_SCHEMA_VERSION) {
    throw new Error('工作流接口响应格式无效');
  }
  if (!Array.isArray(value.data)) throw new Error('工作流接口响应缺少列表');

  const data = value.data.map((raw): ExecutableWorkflowListItem => {
    if (!isRecord(raw)) throw new Error('工作流接口响应包含无效条目');
    return {
      workflowId: requiredString(raw.workflowId, 'workflowId'),
      title: requiredString(raw.title, 'title'),
      packId: packId(raw.packId),
      command: requiredCommand(raw.command),
      updatedAt: updatedAt(raw.updatedAt),
    };
  });

  const rawPagination = value.pagination;
  if (!isRecord(rawPagination)) throw new Error('工作流接口响应缺少分页信息');
  const pagination: ExecutableWorkflowPagination = {
    page: boundedInteger(rawPagination.page, 'page', 1),
    pageSize: boundedInteger(rawPagination.pageSize, 'pageSize', 1),
    total: boundedInteger(rawPagination.total, 'total', 0),
    totalPages: boundedInteger(rawPagination.totalPages, 'totalPages', 0),
  };
  if (data.length > pagination.pageSize) throw new Error('工作流接口分页页大小无效');
  if (data.length > pagination.total) throw new Error('工作流接口分页总数无效');
  const expectedTotalPages = pagination.total === 0 ? 0 : Math.ceil(pagination.total / pagination.pageSize);
  if (pagination.totalPages !== expectedTotalPages) {
    throw new Error('工作流接口分页总页数无效');
  }

  return { data, pagination };
}
