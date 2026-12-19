/** @jest-environment jsdom */

import TaskEscortFlowConfig from '@/components/BotWorkshop/TaskEscortFlowConfig';
import { useTaskEscortFlowConfig } from '@/hooks/useTaskEscortFlowConfig';
import { BackendRequestError, backendRequest } from '@/services/backendApi/httpClient';
import { useExternalAuthStore } from '@/stores/externalAuthStore';
import { useIdentityStore } from '@/stores/identityStore';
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

const editor = { editable: true, serviceMode: 'non-service' } as const;

beforeEach(() => {
  useIdentityStore.getState().reset();
  useExternalAuthStore.getState().reset();
  jest.mocked(backendRequest).mockReset();
  HTMLElement.prototype.hasPointerCapture = jest.fn(() => false);
  HTMLElement.prototype.setPointerCapture = jest.fn();
  HTMLElement.prototype.releasePointerCapture = jest.fn();
  HTMLElement.prototype.scrollIntoView = jest.fn();
});

async function openCreation(checkId: () => Promise<never>) {
  mockedUseTaskEscortFlowConfig.mockImplementation(
    jest.requireActual('@/hooks/useTaskEscortFlowConfig').useTaskEscortFlowConfig,
  );
  const request = jest.mocked(backendRequest);
  request.mockImplementation(async (path) => {
    if (path === '/api/workflows/executable') {
      return { schemaVersion: 'chat-executable-workflows/v1', data: [], pagination: { page: 1, pageSize: 50, total: 0, totalPages: 0 } };
    }
    if (path.endsWith('/facades')) return [];
    if (path.endsWith('/risk-processor')) return checkId();
    throw new Error(`Unexpected write: ${path}`);
  });
  useIdentityStore.getState().setCurrentIdentityId('editor-A');
  const props = { ...editor, botId: 'bot-1', bindingOwnerId: 'owner-1', botOwnerId: 'space-1', enabled: true };
  const { rerender } = render(<TaskEscortFlowConfig {...props} />);
  const open = () => screen.getByRole('button', { name: '从 YAML 创建工作流' });
  await waitFor(() => expect(open()).toBeEnabled());
  fireEvent.click(open());
  fireEvent.change(screen.getByLabelText('粘贴 YAML'), {
    target: { value: 'id: risk-processor\nversion: "1"\ntitle: private-a\nnodes: []' },
  });
  fireEvent.change(screen.getByLabelText('命令（可选）'), { target: { value: 'private-a' } });
  fireEvent.change(screen.getByLabelText('备注（可选）'), { target: { value: 'private-a' } });
  return { request, props, rerender, open };
}

test('revoking edit access cancels YAML creation before a deferred ID check can issue the save', async () => {
  let finish!: () => void;
  const gate = new Promise<void>((resolve) => { finish = resolve; });
  const checkId = jest.fn(async () => {
    await gate;
    const message = 'Workflow "risk-processor" not found';
    throw new BackendRequestError(message, { status: 404, apiPath: '/openapi/v1/harnessflow/api/workflows/risk-processor',
      data: { error: 'Not Found', message } });
  });
  const { request, props, rerender } = await openCreation(checkId);
  fireEvent.click(screen.getByRole('button', { name: '创建' }));
  await waitFor(() => expect(checkId).toHaveBeenCalledTimes(1));
  rerender(<TaskEscortFlowConfig {...props} editable={false} />);
  await act(async () => { finish(); await gate; });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(request.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
});

test.each(['auth', 'human', 'batched'])('discards the whole YAML draft on %s scope changes', async (change) => {
  const { open, request } = await openCreation(async () => { throw new Error('No ID check expected'); });
  act(() => {
    if (change === 'auth') useExternalAuthStore.getState().bumpAuthEpoch();
    else useIdentityStore.getState().setCurrentIdentityId('editor-B');
    if (change === 'batched') useIdentityStore.getState().setCurrentIdentityId('editor-A');
  });
  await waitFor(() => expect(open()).toBeEnabled());
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  fireEvent.click(open());
  expect(screen.getByLabelText('粘贴 YAML')).toHaveValue('');
  expect(screen.getByLabelText('命令（可选）')).toHaveValue('');
  expect(screen.getByLabelText('备注（可选）')).toHaveValue('');
  expect(request.mock.calls.some(([, options]) => options?.method === 'POST')).toBe(false);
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
  render(<TaskEscortFlowConfig {...editor} {...scope} bindingOwnerId="owner-1" enabled />);
  expect(await screen.findByText(/核对你的 Bot 访问权限和工作流执行授权/)).toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent('已启用 0 / 1 个流程');
  expect(screen.getAllByRole('button', { name: /^查看流程：/ })).toHaveLength(1);
  screen.getByRole('combobox', { name: '选择工作流' }).focus();
  await user.keyboard('{ArrowDown}{Enter}');
  await user.click(await screen.findByRole('button', { name: 'YAML' }));
  expect(screen.getByText(/id: risk-processor/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '保存' }));
  expect(request.mock.calls).toEqual([
    [executable, expect.objectContaining({
      method: 'GET', injectUserId: false,
      params: { botRef: 'bot-1:owner-1', purpose: 'configuration', page: 1, pageSize: 50 },
    })],
    [`${binding}/permissions`, expect.objectContaining({ method: 'GET', params: { botRef: 'bot-1:owner-1' } })],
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
    botType: 'personal', canManageBinding: true,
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
  render(<TaskEscortFlowConfig {...editor} botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />);
  expect(await screen.findByText('已启用 1 / 1 个流程')).toBeInTheDocument();
  const refresh = screen.getByRole('button', { name: '刷新' });
  const create = screen.getByRole('button', { name: '从 YAML 创建工作流' });
  fireEvent.click(screen.getByRole('switch', { name: `启用绑定：${title}` }));
  await waitFor(() => expect(request).toHaveBeenCalledWith(
    `${route}/permissions/4/version-config`, expect.objectContaining({ method: 'PUT', params: { botRef: 'bot-1:owner-1' } }),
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

  render(<TaskEscortFlowConfig {...editor} botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />);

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

  render(<TaskEscortFlowConfig {...editor} bindingOwnerId="owner-1" botId="bot-1" enabled />);

  expect(await screen.findByText('仅显示你和当前 Bot 都有执行权限的工作流。')).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: '选择工作流' })).toBeDisabled();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(request.mock.calls.map(([path]) => path)).toEqual(['/api/workflows/executable']);
});

test('opens the YAML creation dialog and submits the form', async () => {
  const createWorkflowFromYaml = jest.fn().mockResolvedValue({ ok: true });
  mockedUseTaskEscortFlowConfig.mockReturnValue({
    generation: 1,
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

  render(<TaskEscortFlowConfig {...editor} botOwnerId="space-1" botId="bot-1" enabled />);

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

test('read-only Bot details allow inspection, not binding, workflow creation or DAG saves', async () => {
  const workflowId = 'risk';
  const request = jest.mocked(backendRequest);
  request.mockImplementation(async (path) =>
    path.endsWith('/releases')
      ? { workflowId, versions: [], active: null }
      : [{
          botType: 'service', canManageBinding: true,
          id: 1, botId: 'bot', botOwnerId: 'owner', bindingEnabled: 1,
          versionMode: 'follow', primaryReleaseId: null, bindingRevision: '2',
        }],
  );
  const state = {
    generation: 1,
    workflows: [{ workflowId, title: '风控', packId: null, updatedAt: 1 }],
    selectedWorkflowId: workflowId,
    spec: { id: workflowId, title: '风控', version: '1', nodes: [] },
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
  const props = { bindingOwnerId: 'owner', botId: 'bot', serviceMode: 'service', enabled: true } as const;
  const { rerender } = render(<TaskEscortFlowConfig {...props} editable />);
  expect(await screen.findByText(/此工作流从未发布/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '从 YAML 创建工作流' }));
  expect(screen.getByRole('dialog')).toBeInTheDocument();
  rerender(<TaskEscortFlowConfig {...props} editable={false} />);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(await screen.findByText('已启用 1 / 1 个流程')).toBeInTheDocument();
  expect(screen.getByRole('switch')).toBeDisabled();
  expect(screen.getByRole('button', { name: '从 YAML 创建工作流' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }));
  expect(screen.getByText(/id: risk/)).toBeInTheDocument();
  const save = screen.getByRole('button', { name: '保存' });
  expect(save).toBeDisabled();
  fireEvent.click(save);
  expect(state.saveSpec).not.toHaveBeenCalled();
  expect(state.createWorkflowFromYaml).not.toHaveBeenCalled();
  expect(request.mock.calls.every(([, options]) => options?.method === 'GET')).toBe(true);
});

test('selects a workflow without a binding and shows its existing YAML editor view', async () => {
  const workflows = [{ workflowId: 'risk-processor', title: '风险处理器', packId: null, updatedAt: 1 }];
  const spec = { id: 'risk-processor', title: '风险处理器', version: 'draft-7', nodes: [] };
  const request = jest.mocked(backendRequest);
  request.mockImplementation(async (path) =>
    path.endsWith('/releases') ? { workflowId: 'risk-processor', versions: [], active: null } : [],
  );
  const state = {
    generation: 1,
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
  const panel = <TaskEscortFlowConfig {...editor} botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />;
  const { rerender } = render(panel);

  expect(await screen.findByText(/没有此工作流的精确执行授权/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查看流程：风险处理器' }));
  expect(state.selectWorkflow).toHaveBeenCalledWith('risk-processor');
  expect(mockedUseTaskEscortFlowConfig).toHaveBeenCalledWith({
    botOwnerId: 'space-1', bindingOwnerId: 'owner-1', botId: 'bot-1', enabled: true, editable: true,
  });
  mockedUseTaskEscortFlowConfig.mockReturnValue({ ...state, selectedWorkflowId: spec.id, spec });
  rerender(<TaskEscortFlowConfig {...editor} botOwnerId="space-1" bindingOwnerId="owner-1" botId="bot-1" enabled />);
  fireEvent.click(screen.getByRole('button', { name: 'YAML' }));
  expect(screen.getByText('WorkflowSpec YAML')).toBeInTheDocument();
  expect(screen.getByText(/id: risk-processor/)).toHaveTextContent('version: draft-7');
  expect(state.saveSpec).not.toHaveBeenCalled();
  expect(request.mock.calls.every(([, options]) => options?.method === 'GET')).toBe(true);
});
