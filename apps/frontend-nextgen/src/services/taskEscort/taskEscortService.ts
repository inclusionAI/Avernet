import type {
  FacadeBinding,
  FlowRun,
  FlowRunsParams,
  NodeExecution,
  SaveWorkflowRequest,
  WorkflowListItem,
  WorkflowSpec,
  WorkflowTypeRow,
} from '@/services/backendApi';
import {
  getFlowRun,
  getWorkflow,
  listFacadeBindings,
  listFlowRuns,
  listWorkflows,
  listWorkflowTypes,
  saveWorkflow,
} from '@/services/backendApi';
import { editorController } from '@/services/backendApi/harnessFlow/editorController';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { resolveWorkflowBindingTarget } from '@/domain/taskEscortWorkflowBinding';
import { listExecutableWorkflows } from '@/services/backendApi/workflows/workflowController';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useIdentityStore } from '@/stores/identityStore';
import { load as yamlLoad } from 'js-yaml';

export type { NodeExecution };

export interface FlowRunDetail {
  run: FlowRun;
  nodes: NodeExecution[];
}

export type WorkflowImportErrorField = 'yaml' | 'command';

export class WorkflowImportValidationError extends Error {
  constructor(public readonly field: WorkflowImportErrorField, message: string) {
    super(message);
    this.name = 'WorkflowImportValidationError';
  }
}

export interface CreateWorkflowFromYamlInput {
  yaml: string;
  command?: string;
  remark?: string;
  botOwnerId?: string;
  botId?: string;
}

const COMMAND_PATTERN = /^[a-z0-9][a-z0-9_-]*[a-z0-9]$/;
const EXECUTABLE_WORKFLOW_PAGE_SIZE = 50;
const EXECUTABLE_WORKFLOW_COLLECTION_CHANGED = '可执行工作流列表已变化，请刷新后重试';

export function resolveTaskEscortWorkflowBotRef(botId?: string, ownerId?: string): string | null {
  const target = resolveWorkflowBindingTarget(botId, ownerId);
  return target ? `${target.botId}:${target.botOwnerId}` : null;
}

function duplicateWorkflowId(workflowId: string): WorkflowImportValidationError {
  return new WorkflowImportValidationError('yaml', `工作流 ID "${workflowId}" 已存在，请修改 id 后重试`);
}

function parseWorkflowYaml(yaml: string, workflows: WorkflowListItem[]): WorkflowSpec {
  const trimmedYaml = yaml.trim();
  if (!trimmedYaml) {
    throw new WorkflowImportValidationError('yaml', '请粘贴 YAML 内容');
  }

  let parsed: unknown;
  try {
    parsed = yamlLoad(trimmedYaml);
  } catch (error) {
    throw new WorkflowImportValidationError('yaml', error instanceof Error ? error.message : 'YAML 语法错误');
  }

  if (
    !parsed ||
    typeof parsed !== 'object' ||
    !('id' in parsed) ||
    typeof parsed.id !== 'string' ||
    !parsed.id ||
    !('version' in parsed) ||
    !parsed.version ||
    !('title' in parsed) ||
    !parsed.title ||
    !('nodes' in parsed) ||
    !Array.isArray(parsed.nodes)
  ) {
    throw new WorkflowImportValidationError('yaml', '无效：YAML 必须包含 id、version、title 和 nodes 数组');
  }

  const spec = parsed as WorkflowSpec;
  if (workflows.some((workflow) => workflow.workflowId === spec.id)) {
    throw duplicateWorkflowId(spec.id);
  }
  return spec;
}

function isLegacyWorkflowReadMiss({ status, data }: BackendRequestError, workflowId: string): boolean {
  if (!data || typeof data !== 'object' || !('error' in data) || !('message' in data)) return false;
  return (
    (status === 404 && data.error === 'Not Found' && data.message === `Workflow "${workflowId}" not found`) ||
    (status === 403 && data.error === 'Forbidden' && data.message === 'No view permission for this workflow')
  );
}

async function checkWorkflowIdBeforeCreate(workflowId: string, signal?: AbortSignal): Promise<void> {
  const userId = useIdentityStore.getState().currentIdentityId;
  const identity = userId ? { user_id: userId } : {};
  try {
    await editorController.workflow(workflowId, identity, signal);
  } catch (error) {
    if (!(error instanceof BackendRequestError) || !isLegacyWorkflowReadMiss(error, workflowId)) throw error;
    if (error.toastKey) useErrorNotifyStore.getState().cancel(error.toastKey);
    signal?.throwIfAborted();
    if (error.status === 404) return;

    // Some legacy wildcard grants allow editing even when the spec is not viewable.
    const access = await editorController.access(workflowId, identity, signal);
    signal?.throwIfAborted();
    if (access?.workflowId !== workflowId || access.canEdit !== false) {
      throw new WorkflowImportValidationError('yaml', `无法确认工作流 ID "${workflowId}" 可用于新建，请修改 id 后重试`);
    }
    return;
  }
  signal?.throwIfAborted();
  throw duplicateWorkflowId(workflowId);
}

function resolveFacade(
  spec: WorkflowSpec,
  commandInput: string | undefined,
  remarkInput: string | undefined,
  bindings: FacadeBinding[],
): { command: string; remark?: string } {
  const command = commandInput?.trim() || spec.id;
  if (!COMMAND_PATTERN.test(command)) {
    throw new WorkflowImportValidationError(
      'command',
      '命令必须为 kebab-case 或 snake-case（小写字母、数字、连字符、下划线）',
    );
  }
  const existing = bindings.find((binding) => binding.command === command && binding.workflowId !== spec.id);
  if (existing) {
    throw new WorkflowImportValidationError('command', `命令 "/${command}" 已绑定到工作流 "${existing.workflowId}"`);
  }
  const remark = remarkInput?.trim();
  return { command, ...(remark ? { remark } : {}) };
}

function assertArray<T>(data: unknown, label: string): T[] {
  if (!Array.isArray(data)) {
    throw new Error(`后端返回了非预期的数据类型: ${label} 期望数组，实际为 ${typeof data}`);
  }
  return data as T[];
}

export const taskEscortService = {
  async listWorkflowTypes(botOwnerId?: string, botId?: string): Promise<WorkflowTypeRow[]> {
    const data = await listWorkflowTypes(botOwnerId, botId);
    return assertArray<WorkflowTypeRow>(data, 'listWorkflowTypes');
  },

  async listFlowRuns(params: FlowRunsParams): Promise<FlowRun[]> {
    const res = await listFlowRuns(params);
    if (!res || !Array.isArray(res.runs)) {
      throw new Error('后端返回了非预期的数据类型: listFlowRuns 期望 { runs: [...] } 结构');
    }
    return res.runs;
  },

  async listWorkflows(botOwnerId?: string, botId?: string): Promise<WorkflowListItem[]> {
    const data = await listWorkflows(botOwnerId, botId);
    return assertArray<WorkflowListItem>(data, 'listWorkflows');
  },

  async listExecutableWorkflowsForBot(botRef: string, signal: AbortSignal): Promise<WorkflowListItem[]> {
    const pageSize = EXECUTABLE_WORKFLOW_PAGE_SIZE;
    const workflows: WorkflowListItem[] = [];
    const seen = new Set<string>();
    let total = 0;
    let totalPages = 0;

    // Offset pages are fetched independently. Reject observable drift rather than returning a partial list.
    for (let page = 1; page === 1 || page <= totalPages; page++) {
      signal.throwIfAborted();
      const { data, pagination } = await listExecutableWorkflows({
        botRef,
        page,
        pageSize,
        signal,
        purpose: 'configuration',
      });
      signal.throwIfAborted();

      if (page === 1) {
        total = pagination.total;
        totalPages = Math.ceil(total / pageSize);
      }
      if (
        pagination.page !== page ||
        pagination.pageSize !== pageSize ||
        pagination.total !== total ||
        pagination.totalPages !== totalPages ||
        data.length !== Math.min(pageSize, total - (page - 1) * pageSize)
      ) {
        throw new Error(EXECUTABLE_WORKFLOW_COLLECTION_CHANGED);
      }

      for (const { workflowId, title, packId, updatedAt } of data) {
        if (seen.has(workflowId)) throw new Error(EXECUTABLE_WORKFLOW_COLLECTION_CHANGED);
        seen.add(workflowId);
        workflows.push({ workflowId, title, packId, updatedAt });
      }
    }
    return workflows;
  },

  async getWorkflow(workflowId: string): Promise<WorkflowSpec> {
    return getWorkflow(workflowId);
  },
  async getFlowRun(flowId: string): Promise<FlowRunDetail> {
    const detail = await getFlowRun(flowId);
    return { run: detail.run, nodes: detail.nodes ?? [] };
  },

  async saveWorkflow(body: SaveWorkflowRequest): Promise<WorkflowSpec> {
    return saveWorkflow(body);
  },

  async saveWorkflowSpec(
    workflowId: string,
    spec: WorkflowSpec,
    botOwnerId?: string,
    botId?: string,
  ): Promise<WorkflowSpec> {
    return saveWorkflow({
      workflowId,
      spec,
      ...(botOwnerId ? { botOwnerId } : {}),
      ...(botId ? { botId } : {}),
    });
  },

  async createWorkflowFromYaml(
    input: CreateWorkflowFromYamlInput,
    workflows: WorkflowListItem[],
    signal?: AbortSignal,
  ): Promise<WorkflowSpec> {
    signal?.throwIfAborted();
    const spec = parseWorkflowYaml(input.yaml, workflows);
    const bindings = assertArray<FacadeBinding>(await listFacadeBindings(), 'listFacadeBindings');
    signal?.throwIfAborted();
    const facade = resolveFacade(spec, input.command, input.remark, bindings);
    const specWithFacade: WorkflowSpec = { ...spec, facade };
    // Check immediately before the legacy upsert. This narrows the race window but is not atomic.
    await checkWorkflowIdBeforeCreate(spec.id, signal);
    signal?.throwIfAborted();
    return saveWorkflow({
      workflowId: spec.id,
      spec: specWithFacade,
      ...(input.botOwnerId ? { botOwnerId: input.botOwnerId } : {}),
      ...(input.botId ? { botId: input.botId } : {}),
      facade,
    });
  },
};
