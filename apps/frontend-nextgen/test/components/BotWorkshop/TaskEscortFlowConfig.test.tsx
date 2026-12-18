/** @jest-environment jsdom */

import TaskEscortFlowConfig from '@/components/BotWorkshop/TaskEscortFlowConfig';
import { useTaskEscortFlowConfig } from '@/hooks/useTaskEscortFlowConfig';
import { BackendRequestError, backendRequest } from '@/services/backendApi/httpClient';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

jest.mock('@/hooks/useTaskEscortFlowConfig');
jest.mock('@/services/backendApi/httpClient', () => ({
  ...jest.requireActual('@/services/backendApi/httpClient'),
  backendRequest: jest.fn(),
}));
jest.mock('@/components/BotWorkshop/TaskEscortFlowConfig/WorkflowDagView', () => () => null);

const mockedUseTaskEscortFlowConfig = useTaskEscortFlowConfig as jest.MockedFunction<typeof useTaskEscortFlowConfig>;

beforeEach(() => {
  jest.mocked(backendRequest).mockReset();
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

test('executable workflows feed both the binding cards and selector without changing DAG saves', async () => {
  const request = jest.mocked(backendRequest);
  const dag = '/openapi/v1/harnessflow/api/workflows';
  const workflowId = 'risk-processor';
  const binding = `/api/workflows/${workflowId}/binding-management`;
  const spec = { id: workflowId, title: '风险处理器', version: '1', nodes: [] };
  const scope = { botOwnerId: 'space-1', botId: 'bot-1:owner-1' };
  const executable = '/api/workflows/executable';
  request.mockImplementation(async (path) => {
    if (path === executable) {
      return {
        schemaVersion: 'chat-executable-workflows/v1',
        data: [{ workflowId, title: spec.title, command: workflowId, packId: null, updatedAt: 1 }],
        pagination: { page: 1, pageSize: 50, total: 1, totalPages: 1 },
      };
    }
    if (path === `${binding}/permissions` || path === `${binding}/releases`)
      throw new BackendRequestError('denied', { apiPath: path, status: 403 });
    if (path === `${dag}/${workflowId}` || path === `${dag}/save`) return spec;
    throw new Error(`Unexpected request: ${path}`);
  });
  mockedUseTaskEscortFlowConfig.mockImplementation(
    jest.requireActual('@/hooks/useTaskEscortFlowConfig').useTaskEscortFlowConfig,
  );
  const user = userEvent.setup();
  render(<TaskEscortFlowConfig {...scope} bindingOwnerId="owner-1" enabled />);
  expect(await screen.findByText(/确认你的编辑权限/)).toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent('已启用 0 / 1 个流程');
  expect(screen.getAllByRole('button', { name: /^查看流程：/ })).toHaveLength(1);
  screen.getByRole('combobox', { name: '选择工作流' }).focus();
  await user.keyboard('{ArrowDown}{Enter}');
  await user.click(await screen.findByRole('button', { name: 'YAML' }));
  expect(screen.getByText(/id: risk-processor/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '保存' }));
  expect(request.mock.calls).toEqual([
    [executable, expect.objectContaining({
      method: 'GET', injectUserId: false, params: { botRef: 'bot-1:owner-1', page: 1, pageSize: 50 },
    })],
    [`${binding}/permissions`, expect.objectContaining({ method: 'GET' })],
    [`${dag}/${workflowId}`, { method: 'GET' }],
    [`${dag}/save`, { method: 'POST', data: { workflowId, spec, ...scope } }],
  ]);
});

test('does not refresh or start YAML creation while a binding write is awaiting confirmation', async () => {
  const request = jest.mocked(backendRequest);
  const workflowId = 'risk-processor';
  const title = '风险处理器';
  const route = `/api/workflows/${workflowId}/binding-management`;
  const prior = {
    id: 4, botId: 'bot-1', botOwnerId: 'owner-1', bindingEnabled: 1,
    versionMode: 'follow', primaryReleaseId: null, bindingRevision: '10',
  };
  const saved = { ...prior, bindingEnabled: 0, bindingRevision: '11' };
  let current = prior;
  let finishSave!: () => void;
  let saveSignal: AbortSignal | undefined;
  const saveGate = new Promise<void>((resolve) => { finishSave = resolve; });
  request.mockImplementation(async (url, options) => {
    if (url === '/api/workflows/executable') {
      return {
        schemaVersion: 'chat-executable-workflows/v1',
        data: [{ workflowId, title, command: workflowId, packId: null, updatedAt: 1 }],
        pagination: { page: 1, pageSize: 50, total: 1, totalPages: 1 },
      };
    }
    if (url === `${route}/permissions`) return [current];
    if (url === `${route}/releases`) return { workflowId, versions: [], active: null };
    if (url === `${route}/permissions/4/version-config` && options?.method === 'PUT') {
      saveSignal = options.signal;
      await saveGate;
      current = saved;
      return { ...saved, ok: true, permissionId: saved.id };
    }
    throw new Error(`Unexpected request ${url}`);
  });
  mockedUseTaskEscortFlowConfig.mockImplementation(
    jest.requireActual('@/hooks/useTaskEscortFlowConfig').useTaskEscortFlowConfig,
  );
  render(<TaskEscortFlowConfig botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />);
  expect(await screen.findByText('已启用 1 / 1 个流程')).toBeInTheDocument();
  const refresh = screen.getByRole('button', { name: '刷新' });
  const create = screen.getByRole('button', { name: '从 YAML 创建工作流' });
  fireEvent.click(screen.getByRole('switch', { name: `启用绑定：${title}` }));
  await waitFor(() => expect(request).toHaveBeenCalledWith(
    `${route}/permissions/4/version-config`, expect.objectContaining({ method: 'PUT' }),
  ));
  expect(refresh).toBeDisabled();
  expect(create).toBeDisabled();
  fireEvent.click(refresh);
  expect(request.mock.calls.filter(([url]) => url === '/api/workflows/executable')).toHaveLength(1);

  await act(async () => finishSave());
  expect(await screen.findByText('已启用 0 / 1 个流程')).toBeInTheDocument();
  expect(saveSignal?.aborted).toBe(false);
  expect(refresh).toBeEnabled();
  expect(create).toBeEnabled();
  fireEvent.click(refresh);
  await waitFor(() => expect(request.mock.calls.filter(([url]) => url === '/api/workflows/executable')).toHaveLength(2));
});

test('list failure shows a single error and never fetches legacy lists or binding cards', async () => {
  const request = jest.mocked(backendRequest);
  request.mockRejectedValue(new BackendRequestError('工作流列表暂不可用', {
    apiPath: '/api/workflows/executable', status: 503,
  }));
  mockedUseTaskEscortFlowConfig.mockImplementation(
    jest.requireActual('@/hooks/useTaskEscortFlowConfig').useTaskEscortFlowConfig,
  );

  render(<TaskEscortFlowConfig botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />);

  expect(await screen.findByRole('alert')).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: '选择工作流' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: /^查看流程：/ })).not.toBeInTheDocument();
  expect(request.mock.calls.map(([path]) => path)).toEqual(['/api/workflows/executable']);
});

test('an authorized empty list explains why no workflows appear', async () => {
  const request = jest.mocked(backendRequest);
  request.mockResolvedValue({
    schemaVersion: 'chat-executable-workflows/v1',
    data: [],
    pagination: { page: 1, pageSize: 50, total: 0, totalPages: 0 },
  });
  mockedUseTaskEscortFlowConfig.mockImplementation(
    jest.requireActual('@/hooks/useTaskEscortFlowConfig').useTaskEscortFlowConfig,
  );

  render(<TaskEscortFlowConfig bindingOwnerId="owner-1" botId="bot-1" enabled />);

  expect(await screen.findByText('仅显示你和当前 Bot 都有执行权限的工作流。')).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: '选择工作流' })).toBeDisabled();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(request.mock.calls.map(([path]) => path)).toEqual(['/api/workflows/executable']);
});

test('opens the YAML creation dialog and submits the form', async () => {
  const createWorkflowFromYaml = jest.fn().mockResolvedValue({ ok: true });
  mockedUseTaskEscortFlowConfig.mockReturnValue({
    workflows: [],
    selectedWorkflowId: null,
    spec: null,
    isLoadingList: false,
    isLoadingSpec: false,
    isCreatingWorkflow: false,
    isSaving: false,
    error: null,
    selectWorkflow: jest.fn(),
    refreshList: jest.fn().mockResolvedValue(undefined),
    createWorkflowFromYaml,
    updateSpec: jest.fn(),
    saveSpec: jest.fn().mockResolvedValue({ ok: true }),
  });

  render(<TaskEscortFlowConfig botOwnerId="space-1" botId="bot-1" enabled />);

  fireEvent.click(screen.getByRole('button', { name: '从 YAML 创建工作流' }));
  expect(screen.getByRole('dialog', { name: '从 YAML 创建工作流' })).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText('粘贴 YAML'), { target: { value: 'id: risk-processor' } });
  fireEvent.change(screen.getByLabelText('命令（可选）'), { target: { value: 'risk_processor' } });
  fireEvent.change(screen.getByLabelText('备注（可选）'), { target: { value: '稳定版' } });
  fireEvent.click(screen.getByRole('button', { name: '创建' }));

  await waitFor(() =>
    expect(createWorkflowFromYaml).toHaveBeenCalledWith({
      yaml: 'id: risk-processor',
      command: 'risk_processor',
      remark: '稳定版',
    }),
  );
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
});

test('selects a workflow without a binding and shows its existing YAML editor view', async () => {
  const workflows = [{ workflowId: 'risk-processor', title: '风险处理器', packId: null, updatedAt: 1 }];
  const spec = { id: 'risk-processor', title: '风险处理器', version: 'draft-7', nodes: [] };
  const request = jest.mocked(backendRequest);
  request.mockImplementation(async (path) =>
    path.endsWith('/releases') ? { workflowId: 'risk-processor', versions: [], active: null } : [],
  );
  const state = {
    workflows,
    selectedWorkflowId: null,
    spec: null,
    isLoadingList: false,
    isLoadingSpec: false,
    isCreatingWorkflow: false,
    isSaving: false,
    error: null,
    selectWorkflow: jest.fn(),
    refreshList: jest.fn(),
    createWorkflowFromYaml: jest.fn(),
    updateSpec: jest.fn(),
    saveSpec: jest.fn(),
  };
  mockedUseTaskEscortFlowConfig.mockReturnValue(state);
  const panel = <TaskEscortFlowConfig botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />;
  const { rerender } = render(panel);

  expect(await screen.findByText(/添加精确记录/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查看流程：风险处理器' }));
  expect(state.selectWorkflow).toHaveBeenCalledWith('risk-processor');
  expect(mockedUseTaskEscortFlowConfig).toHaveBeenCalledWith({
    botOwnerId: 'space-1', bindingOwnerId: 'owner-1', botId: 'bot-1', enabled: true,
  });
  mockedUseTaskEscortFlowConfig.mockReturnValue({ ...state, selectedWorkflowId: spec.id, spec });
  rerender(<TaskEscortFlowConfig botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />);
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }));
  expect(screen.getByText('WorkflowSpec YAML')).toBeInTheDocument();
  expect(screen.getByText(/id: risk-processor/)).toHaveTextContent('version: draft-7');
  expect(state.saveSpec).not.toHaveBeenCalled();
  expect(request.mock.calls.every(([, options]) => options?.method === 'GET')).toBe(true);
});
