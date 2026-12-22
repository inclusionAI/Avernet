import { listFacadeBindings, listWorkflows, saveWorkflow } from '@/services/backendApi';
import { backendRequest, BackendRequestError } from '@/services/backendApi/httpClient';
import {
  listExecutableWorkflows,
  type ExecutableWorkflowPage,
} from '@/services/backendApi/workflows/workflowController';
import { taskEscortService, WorkflowImportValidationError } from '@/services/taskEscort/taskEscortService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useIdentityStore } from '@/stores/identityStore';

jest.mock('@/services/backendApi', () => ({
  getFlowRun: jest.fn(),
  getWorkflow: jest.fn(),
  listFacadeBindings: jest.fn(),
  listFlowRuns: jest.fn(),
  listWorkflows: jest.fn(),
  listWorkflowTypes: jest.fn(),
  saveWorkflow: jest.fn(),
}));

jest.mock('@/services/backendApi/workflows/workflowController', () => ({
  listExecutableWorkflows: jest.fn(),
}));

jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));

const mockedListFacadeBindings = listFacadeBindings as jest.MockedFunction<typeof listFacadeBindings>;
const mockedSaveWorkflow = saveWorkflow as jest.MockedFunction<typeof saveWorkflow>;
const mockedListExecutableWorkflows = jest.mocked(listExecutableWorkflows);
const mockedRequest = jest.mocked(backendRequest);

function executablePage(page: number, total: number): ExecutableWorkflowPage {
  const pageSize = 50;
  const offset = (page - 1) * pageSize;
  const data = Array.from({ length: Math.min(pageSize, total - offset) }, (_, index) => {
    const id = offset + index + 1;
    return {
      workflowId: `workflow-${id}`,
      title: `Workflow ${id}`,
      packId: id % 2 === 0 ? 'pack-1' : null,
      command: `run-${id}`,
      updatedAt: total - id,
    };
  });
  return { data, pagination: { page, pageSize, total, totalPages: Math.ceil(total / pageSize) } };
}

describe('taskEscortService.listExecutableWorkflowsForBot', () => {
  const botRef = 'Support-Bot:Owner-007';

  beforeEach(() => {
    mockedListExecutableWorkflows.mockReset();
    jest.mocked(listWorkflows).mockReset();
  });

  test('collects all pages in order as harness workflow rows and forwards the exact bot ref and signal', async () => {
    const { signal } = new AbortController();
    const pages = [executablePage(1, 102), executablePage(2, 102), executablePage(3, 102)];
    for (const page of pages) mockedListExecutableWorkflows.mockResolvedValueOnce(page);

    const result = await taskEscortService.listExecutableWorkflowsForBot(botRef, signal);

    expect(result).toStrictEqual(
      pages.flatMap(({ data }) =>
        data.map(({ workflowId, title, packId, updatedAt }) => ({ workflowId, title, packId, updatedAt })),
      ),
    );
    expect(mockedListExecutableWorkflows).toHaveBeenCalledTimes(3);
    mockedListExecutableWorkflows.mock.calls.forEach(([args], index) => {
      expect(args).toEqual({ botRef, page: index + 1, pageSize: 50, signal, purpose: 'configuration' });
      expect(args.signal).toBe(signal);
    });
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('returns an empty list for the canonical empty first page', async () => {
    mockedListExecutableWorkflows.mockResolvedValueOnce(executablePage(1, 0));

    await expect(taskEscortService.listExecutableWorkflowsForBot(botRef, new AbortController().signal))
      .resolves.toEqual([]);
    expect(mockedListExecutableWorkflows).toHaveBeenCalledTimes(1);
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test.each([
    { field: 'page', override: { page: 1 } },
    { field: 'pageSize', override: { pageSize: 51 } },
    { field: 'total', override: { total: 106 } },
    { field: 'totalPages', override: { totalPages: 4 } },
  ])('rejects $field drift before making another request', async ({ override }) => {
    const second = executablePage(2, 105);
    mockedListExecutableWorkflows.mockResolvedValueOnce(executablePage(1, 105)).mockResolvedValueOnce({
      ...second,
      pagination: { ...second.pagination, ...override },
    });

    await expect(taskEscortService.listExecutableWorkflowsForBot(botRef, new AbortController().signal))
      .rejects.toThrow('可执行工作流列表已变化');
    expect(mockedListExecutableWorkflows).toHaveBeenCalledTimes(2);
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test.each([1, 3])('rejects a final page with %i rows when exactly 2 are expected', async (rowCount) => {
    const second = executablePage(2, 52);
    mockedListExecutableWorkflows.mockResolvedValueOnce(executablePage(1, 52)).mockResolvedValueOnce({
      ...second,
      data: executablePage(2, 50 + rowCount).data,
    });

    await expect(taskEscortService.listExecutableWorkflowsForBot(botRef, new AbortController().signal))
      .rejects.toThrow('可执行工作流列表已变化');
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('rejects a repeated workflow ID across pages rather than deduplicating', async () => {
    const first = executablePage(1, 51);
    mockedListExecutableWorkflows.mockResolvedValueOnce(first).mockResolvedValueOnce({
      ...executablePage(2, 51),
      data: first.data.slice(0, 1),
    });

    await expect(taskEscortService.listExecutableWorkflowsForBot(botRef, new AbortController().signal))
      .rejects.toThrow('可执行工作流列表已变化');
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('propagates a later request failure instead of returning the collected rows', async () => {
    const error = new Error('Request failed');
    mockedListExecutableWorkflows.mockResolvedValueOnce(executablePage(1, 51)).mockRejectedValueOnce(error);

    await expect(taskEscortService.listExecutableWorkflowsForBot(botRef, new AbortController().signal))
      .rejects.toBe(error);
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('rejects an already aborted signal without issuing a request', async () => {
    const controller = new AbortController();
    controller.abort();

    await expect(taskEscortService.listExecutableWorkflowsForBot(botRef, controller.signal))
      .rejects.toBe(controller.signal.reason);
    expect(mockedListExecutableWorkflows).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('discards even a complete list if the signal aborts while the final page is pending', async () => {
    const controller = new AbortController();
    const reason = new DOMException('Scope changed', 'AbortError');
    mockedListExecutableWorkflows.mockResolvedValueOnce(executablePage(1, 51)).mockImplementationOnce(async () => {
      controller.abort(reason);
      return executablePage(2, 51);
    });

    await expect(taskEscortService.listExecutableWorkflowsForBot(botRef, controller.signal))
      .rejects.toBe(reason);
    expect(mockedListExecutableWorkflows).toHaveBeenCalledTimes(2);
    expect(listWorkflows).not.toHaveBeenCalled();
  });
});

const yaml = `id: risk-processor
version: "1"
title: 风险处理器
nodes: []
`;
const workflowPath = '/openapi/v1/harnessflow/api/workflows/risk-processor';
const noViewPermissionToastKey = 'workflow-view-permission';
const noViewPermission = new BackendRequestError('No view permission for this workflow', {
  status: 403,
  apiPath: workflowPath,
  data: { error: 'Forbidden', message: 'No view permission for this workflow' },
  toastKey: noViewPermissionToastKey,
});
const workflowNotFound = new BackendRequestError('Workflow "risk-processor" not found', {
  status: 404,
  apiPath: workflowPath,
  data: { error: 'Not Found', message: 'Workflow "risk-processor" not found' },
});

describe('taskEscortService.createWorkflowFromYaml', () => {
  beforeEach(() => {
    mockedRequest.mockReset();
    mockedListFacadeBindings.mockReset().mockResolvedValue([]);
    mockedSaveWorkflow.mockReset();
    jest.mocked(listWorkflows).mockReset();
    useIdentityStore.getState().setCurrentIdentityId('current-user');
  });

  afterEach(() => {
    useIdentityStore.getState().reset();
    useErrorNotifyStore.getState().reset();
  });

  test('uses the legacy workflow-specific 404 and saves the parsed YAML in the current bot scope', async () => {
    mockedRequest.mockRejectedValueOnce(workflowNotFound);
    mockedSaveWorkflow.mockImplementation(async (request) => request.spec);

    const result = await taskEscortService.createWorkflowFromYaml(
      { yaml, remark: '稳定版', botOwnerId: 'space-1', botId: 'bot-1' },
      [],
    );

    expect(mockedRequest).toHaveBeenCalledTimes(1);
    expect(mockedRequest).toHaveBeenCalledWith(workflowPath, expect.objectContaining({
      method: 'GET', params: { user_id: 'current-user' },
    }));
    expect(mockedSaveWorkflow).toHaveBeenCalledWith({
      workflowId: 'risk-processor',
      botOwnerId: 'space-1',
      botId: 'bot-1',
      spec: expect.objectContaining({
        id: 'risk-processor',
        title: '风险处理器',
        facade: { command: 'risk-processor', remark: '稳定版' },
      }),
      facade: { command: 'risk-processor', remark: '稳定版' },
    });
    expect(result.id).toBe('risk-processor');
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('rejects an existing workflow id before calling the backend', async () => {
    await expect(
      taskEscortService.createWorkflowFromYaml({ yaml }, [
        { workflowId: 'risk-processor', title: '已有工作流', packId: null, updatedAt: 1 },
      ]),
    ).rejects.toMatchObject<Partial<WorkflowImportValidationError>>({
      field: 'yaml',
      message: '工作流 ID "risk-processor" 已存在，请修改 id 后重试',
    });

    expect(mockedRequest).not.toHaveBeenCalled();
    expect(mockedListFacadeBindings).not.toHaveBeenCalled();
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('rejects a readable existing spec even when it is missing from the executable list', async () => {
    mockedRequest.mockResolvedValueOnce({ id: 'risk-processor', title: 'Existing workflow', nodes: [] });

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [])).rejects.toMatchObject({
      field: 'yaml',
      message: '工作流 ID "risk-processor" 已存在，请修改 id 后重试',
    });
    expect(mockedRequest).toHaveBeenCalledTimes(1);
    expect(mockedListFacadeBindings.mock.invocationCallOrder[0]).toBeLessThan(mockedRequest.mock.invocationCallOrder[0]);
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('checks edit permission after the legacy view denial and forwards the same caller signal', async () => {
    const { signal } = new AbortController();
    mockedRequest.mockRejectedValueOnce(noViewPermission).mockResolvedValueOnce({
      workflowId: 'risk-processor', canView: false, canEdit: false,
    });
    useErrorNotifyStore.getState().enqueue({ toastKey: noViewPermissionToastKey, message: noViewPermission.message });
    mockedSaveWorkflow.mockImplementation(async (request) => request.spec);

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [], signal)).resolves.toHaveProperty('id', 'risk-processor');

    expect(mockedRequest).toHaveBeenCalledTimes(2);
    for (const [index, path] of [workflowPath, `${workflowPath}/access`].entries()) {
      expect(mockedRequest).toHaveBeenNthCalledWith(index + 1, path, expect.objectContaining({
        method: 'GET', params: { user_id: 'current-user' },
      }));
      expect(mockedRequest.mock.calls[index][1]?.signal).toBe(signal);
    }
    expect(useErrorNotifyStore.getState().queue[0]).toHaveProperty('cancelled', true);
    expect(mockedSaveWorkflow).toHaveBeenCalledTimes(1);
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test.each([
    { workflowId: 'risk-processor', canEdit: true },
    { workflowId: 'another-workflow', canEdit: false },
    { workflowId: 'risk-processor', canEdit: 'false' },
    { canEdit: false },
  ])('blocks creation after view denial without a matching boolean false edit decision (%j)', async (access) => {
    mockedRequest.mockRejectedValueOnce(noViewPermission).mockResolvedValueOnce(access);

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [])).rejects.toMatchObject({ field: 'yaml' });
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test.each([401, 403, 404, 503])('blocks creation on an unrecognized preflight HTTP %i', async (status) => {
    const error = new BackendRequestError('Unexpected gateway response', { status, apiPath: workflowPath });
    mockedRequest.mockRejectedValueOnce(error);

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [])).rejects.toBe(error);
    expect(mockedRequest).toHaveBeenCalledTimes(1);
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('does not save if the access check itself fails', async () => {
    const error = new TypeError('Failed to fetch');
    mockedRequest.mockRejectedValueOnce(noViewPermission).mockRejectedValueOnce(error);

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [])).rejects.toBe(error);
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('encodes the YAML workflow ID as a single path segment', async () => {
    mockedRequest.mockResolvedValueOnce({ id: 'risk/processor?#', title: 'Existing', nodes: [] });

    await expect(taskEscortService.createWorkflowFromYaml(
      { yaml: yaml.replace('risk-processor', 'risk/processor?#'), command: 'run-processor' },
      [],
    )).rejects.toMatchObject({ field: 'yaml' });
    expect(mockedRequest).toHaveBeenCalledWith(
      '/openapi/v1/harnessflow/api/workflows/risk%2Fprocessor%3F%23', expect.anything(),
    );
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('does not check the ID or save if the scope changes during the facade lookup', async () => {
    const controller = new AbortController();
    const reason = new DOMException('Scope changed', 'AbortError');
    mockedListFacadeBindings.mockImplementationOnce(async () => {
      controller.abort(reason);
      return [];
    });

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [], controller.signal))
      .rejects.toBe(reason);
    expect(mockedRequest).not.toHaveBeenCalled();
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('does not save if the scope changes while checking the ID', async () => {
    const controller = new AbortController();
    const reason = new DOMException('Scope changed', 'AbortError');
    mockedRequest.mockImplementationOnce(async () => {
      controller.abort(reason);
      throw workflowNotFound;
    });

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [], controller.signal))
      .rejects.toBe(reason);
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });

  test('rejects a command already bound to another workflow', async () => {
    mockedListFacadeBindings.mockResolvedValue([
      { command: 'risk-processor', workflowId: 'other-workflow', packId: null, remark: null },
    ]);

    await expect(taskEscortService.createWorkflowFromYaml({ yaml }, [])).rejects.toMatchObject<
      Partial<WorkflowImportValidationError>
    >({
      field: 'command',
      message: '命令 "/risk-processor" 已绑定到工作流 "other-workflow"',
    });
    expect(mockedSaveWorkflow).not.toHaveBeenCalled();
    expect(listWorkflows).not.toHaveBeenCalled();
  });
});
