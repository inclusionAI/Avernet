/**
 * 工作流菜单 API Controller。
 *
 * 为单聊「+ → 工作流任务」和 Bot「任务护航 → 流程配置」提供可执行工作流列表。
 * 后端接口由 clawweb 提供：
 * - GET /api/workflows/executable：当前登录人 + 指定 Bot 均可执行的工作流；
 * - GET /api/workflows/{workflowId}：旧详情接口，仅供既有非菜单调用方使用。
 * 前端统一使用同源相对路径，由开发/部署代理转发到 clawweb。
 */
import { backendRequest } from '../httpClient';
import {
  MAX_EXECUTABLE_WORKFLOW_QUERY_LENGTH,
  type ExecutableWorkflowListItem,
  parseExecutableWorkflowPage,
  type ExecutableWorkflowPage,
} from './executableWorkflowContract';

export type { ExecutableWorkflowPage, ExecutableWorkflowListItem };

// WorkflowListItem 契约已上移至 src/extensions/contracts/groupTasks.ts（collab-form Task 17 源切片类型完备：
// 槽位编排结果不得依赖本任务栈控制器），此处保留下沉 re-export 兼容既有 taskService/taskEscort 导入面。
import type { WorkflowListItem } from '@/extensions/contracts/groupTasks';
export type { WorkflowListItem };

export interface WorkflowSpec {
  id: string;
  version: string;
  title: string;
  nodes: Array<Record<string, unknown>>;
  facade?: { command?: string; remark?: string };
  [key: string]: unknown;
}

const BASE = '/api/workflows';

export async function listWorkflows(botOwnerId?: string, botId?: string): Promise<WorkflowListItem[]> {
  // ownerBotId 形如 "default:146836"（botId:ownerUserId）。后端把 botId 与 botOwnerId 拼接成完整标识查询，
  // 故 botId 必须取冒号前的裸值；botOwnerId 单独透传 ownerUserId。若 botId 仍带 :146836 后缀会拼重复。
  const bareBotId = botId?.trim().split(':')[0] || undefined;
  const params: Record<string, string> = {};
  if (botOwnerId) params.botOwnerId = botOwnerId;
  if (bareBotId) params.botId = bareBotId;
  const data = await backendRequest<WorkflowListItem[]>(BASE, {
    method: 'GET',
    params: Object.keys(params).length > 0 ? params : undefined,
  });
  if (!Array.isArray(data)) throw new Error('工作流接口响应格式无效');
  return data;
}

export interface ListExecutableWorkflowsArgs {
  /** Exact engine identity, always `${botId}:${ownerId}`. */
  botRef: string;
  /** Configuration also lists grants that have been explicitly disabled for new runs. */
  purpose?: 'configuration';
  page?: number;
  pageSize?: number;
  q?: string;
  signal?: AbortSignal;
}

function assertExecutableArguments({ botRef, page, pageSize, q }: ListExecutableWorkflowsArgs) {
  const colon = botRef.indexOf(':');
  if (
    colon <= 0 ||
    colon === botRef.length - 1 ||
    botRef.indexOf(':', colon + 1) >= 0 ||
    /[\s\u0000-\u001f\u007f]/.test(botRef) ||
    botRef.includes('*')
  ) {
    throw new Error('Bot 身份格式无效');
  }
  if (page !== undefined && (!Number.isSafeInteger(page) || page < 1 || page > 10000)) {
    throw new Error('工作流分页页码无效');
  }
  if (pageSize !== undefined && (!Number.isSafeInteger(pageSize) || pageSize < 1 || pageSize > 100)) {
    throw new Error('工作流分页大小无效');
  }
  if (q !== undefined) {
    if (/[\u0000-\u001f\u007f]/.test(q) || [...q].length > MAX_EXECUTABLE_WORKFLOW_QUERY_LENGTH) {
      throw new Error('工作流搜索词无效');
    }
  }
}

/**
 * 获取可执行工作流的一页。登录身份由服务端验证；必须禁用 HttpClient 的
 * user_id 自动注入，避免客户端 query 被误当作人员身份。
 */
export async function listExecutableWorkflows(args: ListExecutableWorkflowsArgs): Promise<ExecutableWorkflowPage> {
  assertExecutableArguments(args);
  const q = args.q?.trim() ?? '';
  const data = await backendRequest<unknown>(`${BASE}/executable`, {
    method: 'GET',
    injectUserId: false,
    suppressErrorNotification: true,
    signal: args.signal,
    params: {
      botRef: args.botRef,
      ...(args.purpose === 'configuration' ? { purpose: args.purpose } : {}),
      page: args.page ?? 1,
      pageSize: args.pageSize ?? 50,
      ...(q ? { q } : {}),
    },
  });
  return parseExecutableWorkflowPage(data);
}

export function getWorkflowDetail(workflowId: string): Promise<WorkflowSpec> {
  return backendRequest<WorkflowSpec>(`${BASE}/${encodeURIComponent(workflowId)}`, {
    method: 'GET',
  });
}
