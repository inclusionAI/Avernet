/** @jest-environment jsdom */
import { RepairTaskWorkspace } from '@/pages/TaskEscort/parity/evolution/RepairTaskWorkspace';
import { backendRequest } from '@/services/backendApi/httpClient';
import { repairService } from '@/services/taskEscortParity/repairService';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
jest.mock('@/services/taskEscortParity/repairService', () => {
  const { repairService } = jest.requireActual<typeof import('@/services/taskEscortParity/repairService')>(
    '@/services/taskEscortParity/repairService',
  );
  return {
    repairService: {
      ...repairService,
      task: jest.fn(),
      diff: jest.fn(),
      material: jest.fn(),
      trials: jest.fn(),
      verification: jest.fn(),
    },
  };
});
const context = {
  scopeKey: 'u:wf',
  ready: true,
  userId: 'u',
  workflowId: 'wf',
  workflow: null,
  query: { repairTaskId: 't' },
  navigate: jest.fn(),
  refreshWorkflows: jest.fn(),
};
const item = {
  itemId: 'i',
  groupKey: 'g',
  proposalKey: 'p',
  contentRevision: 1,
  previousItemId: null,
  proposal: { summary: '真实优化目标' },
  instruction: 'frozen',
  sources: [{ kind: 'suggestion', suggestionId: 's' }],
};
const revision = {
  workflowId: 'wf',
  taskId: 't',
  revision: 2,
  phase: 'review',
  stateVersion: 1,
  input: { items: [item], baseline: { packCommit: 'base' }, materials: { recordId: 'mat' } },
  draft: { candidateCommit: 'candidate' },
  checks: { passed: true },
  error: null,
  createdAtMs: 1,
  updatedAtMs: 1,
};
const editCapabilities = { generation: true, diff: true, publication: true, reason: null };
const taskRead = jest.mocked(repairService.task);
const write = jest.mocked(backendRequest);
beforeEach(() => {
  jest.resetAllMocks();
  taskRead.mockResolvedValue({
    workflowId: 'wf',
    taskId: 't',
    latestAttempt: revision,
    latestSuccessful: revision,
    revisions: [revision],
    capabilities: editCapabilities,
    release: { approval: null, deployments: [] },
    revisionPage: { page: 1, pageSize: 20, total: 21, totalPages: 2 },
    execution: { status: 'created' },
  });
  (repairService.trials as jest.Mock).mockResolvedValue({ configured: false, trials: [], nextOffset: null });
});
it('supports exact tabs/history and reads real patch/checks without offering writes for a review revision', async () => {
  (repairService.diff as jest.Mock).mockResolvedValue({
    baseCommit: 'base',
    candidateCommit: 'candidate',
    files: [
      {
        path: 'flow.yaml',
        status: 'modified',
        before: 'a',
        after: 'b',
        binary: false,
        truncated: false,
        patch: '@@ -1 +1 @@\n-a\n+b',
      },
    ],
    truncated: false,
  });
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);
  expect(await screen.findByRole('tab', { name: '优化目标' })).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: '改动与发布' }));
  expect(await screen.findByText('flow.yaml')).toBeInTheDocument();
  expect(await screen.findByText(/@@ -1/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '发布' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '下一页版本历史' }));
  await waitFor(() => expect(repairService.task).toHaveBeenLastCalledWith('wf', 't', 'u', 2, expect.any(AbortSignal)));
});
it('reads revision frozen material only and preserves 404, no live original fallback', async () => {
  (repairService.material as jest.Mock).mockRejectedValue(new Error('404：冻结材料不存在'));
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit={false} />);
  fireEvent.click(await screen.findByRole('button', { name: '读取冻结材料 i' }));
  expect(await screen.findByText('404：冻结材料不存在')).toBeInTheDocument();
  expect(repairService.material).toHaveBeenCalledWith('t', 2, 'i', 'u', expect.any(AbortSignal));
});
it('does not read effect or claim success without a successful release receipt', async () => {
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);
  fireEvent.click(await screen.findByRole('tab', { name: '发布后效果' }));
  expect(await screen.findByText(/暂无成功发布回执/)).toBeInTheDocument();
  expect(repairService.verification).not.toHaveBeenCalled();
});
it('does not read diff when server capability is false', async () => {
  const d = await (repairService.task as jest.Mock)();
  (repairService.task as jest.Mock).mockResolvedValue({
    ...d,
    capabilities: { generation: false, diff: false, publication: false, reason: '未配置' },
  });
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit={false} />);
  fireEvent.click(await screen.findByRole('tab', { name: '改动与发布' }));
  expect(await screen.findByText(/差异能力不可用/)).toBeInTheDocument();
  expect(repairService.diff).not.toHaveBeenCalled();
});

function draftingTask(status: string | null = 'created') {
  const latestAttempt = { ...revision, phase: 'drafting', draft: null, checks: null };
  const previous = { ...revision, revision: 1 };
  return {
    workflowId: 'wf',
    taskId: 't',
    latestAttempt,
    latestSuccessful: previous,
    revisions: [latestAttempt, previous],
    capabilities: editCapabilities,
    execution: status === null ? undefined : { status },
    executions: { 1: { status: 'dispatch_failed' }, 2: { status: 'created' } },
  };
}

async function openRetry() {
  fireEvent.click(await screen.findByRole('button', { name: '重试派发' }));
  return within(screen.getByRole('alertdialog', { name: '重试派发修复任务 v2？' }));
}

it.each(['created', 'dispatch_failed'])(
  'only retries a %s current revision after confirmation, then re-reads',
  async (status) => {
    taskRead.mockResolvedValueOnce(draftingTask(status)).mockResolvedValue(draftingTask('dispatched'));
    let acknowledge!: (receipt: unknown) => void;
    write.mockReturnValueOnce(
      new Promise((resolve) => {
        acknowledge = resolve;
      }),
    );
    render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);

    const dialog = await openRetry();
    expect(dialog.getByText(/已冻结的输入/)).toBeInTheDocument();
    expect(write).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: '取消' }));
    expect(write).not.toHaveBeenCalled();
    fireEvent.click((await openRetry()).getByRole('button', { name: '确认重试派发' }));

    expect(write).toHaveBeenCalledTimes(1);
    expect(write).toHaveBeenCalledWith('/openapi/v1/harnessflow/api/workflow-repairs/t/retry-dispatch', {
      method: 'POST',
      data: { expectedRevision: 2 },
      headers: { 'X-User-Id': 'u', 'Cache-Control': 'no-store, no-cache' },
      injectUserId: false,
      retryOnTransient: false,
      suppressErrorNotification: true,
      signal: expect.any(AbortSignal),
    });
    const retry = screen.getByRole('button', { name: '重试派发' });
    expect(retry).toBeDisabled();
    fireEvent.click(retry);
    expect(write).toHaveBeenCalledTimes(1);
    expect(taskRead).toHaveBeenCalledTimes(1);

    await act(async () => acknowledge({ ok: true }));
    expect(taskRead).toHaveBeenCalledTimes(2);
    expect(taskRead).toHaveBeenLastCalledWith('wf', 't', 'u', 1, expect.any(AbortSignal));
    expect(screen.getByText(/已收到重试派发回执/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重新生成' })).toBeDisabled();
  },
);

it.each([null, 'dispatching', 'dispatch_uncertain', 'dispatched', 'running', 'failed', 'cancelled', 'succeeded'])(
  'keeps task-level execution status %s ineligible even when history reports created',
  async (status) => {
    taskRead.mockResolvedValue(draftingTask(status));
    render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);
    expect(await screen.findByText(/最新尝试 v2/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
    expect(write).not.toHaveBeenCalled();
  },
);

it.each([
  ['read-only access', false, true],
  ['generation capability unavailable', true, false],
] as const)('does not offer a retry with %s', async (_label, canEdit, generation) => {
  taskRead.mockResolvedValue({ ...draftingTask(), capabilities: { ...editCapabilities, generation } });
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit={canEdit} />);
  expect(await screen.findByText(/最新尝试 v2/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
  expect(write).not.toHaveBeenCalled();
});

it('does not offer a retry when viewing a historical revision', async () => {
  taskRead.mockResolvedValue(draftingTask());
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);
  expect(await screen.findByRole('button', { name: '重试派发' })).toBeEnabled();
  fireEvent.click(screen.getByText('版本历史'));
  fireEvent.click(screen.getByRole('button', { name: '选择版本 v1' }));
  expect(screen.getByText(/所选 v1/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
  expect(write).not.toHaveBeenCalled();
});

it.each([null, { ok: false }, { ok: 'true' }, { ok: true, error: 'unexpected' }, new Error('transport failure')])(
  'reconciles an unconfirmed retry (%j) without replaying the write',
  async (receipt) => {
    taskRead.mockResolvedValueOnce(draftingTask()).mockResolvedValue(draftingTask('dispatch_uncertain'));
    if (receipt instanceof Error) write.mockRejectedValueOnce(receipt);
    else write.mockResolvedValueOnce(receipt);
    render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);
    fireEvent.click((await openRetry()).getByRole('button', { name: '确认重试派发' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('未能确认重试派发请求');
    expect(taskRead).toHaveBeenCalledTimes(2);
    expect(screen.queryByText(/已收到重试派发回执/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
    expect(write).toHaveBeenCalledTimes(1);
  },
);

it('requires a fresh eligible read and another confirmation before offering a second dispatch', async () => {
  let finishRead!: (value: ReturnType<typeof draftingTask>) => void;
  taskRead.mockResolvedValueOnce(draftingTask()).mockReturnValueOnce(
    new Promise((resolve) => {
      finishRead = resolve;
    }),
  );
  write.mockResolvedValueOnce({ ok: true });
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);

  fireEvent.click((await openRetry()).getByRole('button', { name: '确认重试派发' }));
  expect(await screen.findByRole('status', { name: '正在读取真实数据' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();

  await act(async () => finishRead(draftingTask('dispatch_failed')));
  expect((await openRetry()).getByText(/当前状态：派发失败/)).toBeInTheDocument();
  expect(write).toHaveBeenCalledTimes(1);
});

it('keeps the retry hidden after failed readback, then checks the server again through the read-only recovery', async () => {
  const { repairService: realService } = jest.requireActual<typeof import('@/services/taskEscortParity/repairService')>(
    '@/services/taskEscortParity/repairService',
  );
  taskRead.mockImplementation(realService.task);
  write
    .mockResolvedValueOnce(draftingTask())
    .mockResolvedValueOnce({ ok: true })
    .mockRejectedValueOnce(new Error('任务状态暂不可读'))
    .mockResolvedValueOnce(draftingTask('dispatch_uncertain'));
  render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);

  fireEvent.click((await openRetry()).getByRole('button', { name: '确认重试派发' }));
  expect(await screen.findByText('任务状态暂不可读')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
  expect(write).toHaveBeenLastCalledWith('/openapi/v1/harnessflow/api/workflow-repairs/t', {
    method: 'GET',
    injectUserId: false,
    params: { revisionPage: 1, user_id: 'u' },
    headers: { 'Cache-Control': 'no-store, no-cache' },
    signal: expect.any(AbortSignal),
  });

  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(await screen.findByText(/最新尝试 v2/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试派发' })).not.toBeInTheDocument();
  expect(write.mock.calls.map(([, options]) => options?.method)).toEqual(['GET', 'POST', 'GET', 'GET']);
});

it('aborts an old identity’s retry and does not refresh the new scope on late completion', async () => {
  taskRead.mockResolvedValue(draftingTask());
  let acknowledge!: (receipt: unknown) => void;
  write.mockReturnValueOnce(
    new Promise((resolve) => {
      acknowledge = resolve;
    }),
  );
  const { rerender } = render(<RepairTaskWorkspace context={context} taskId="t" canEdit />);
  fireEvent.click((await openRetry()).getByRole('button', { name: '确认重试派发' }));
  const signal = write.mock.calls[0][1]?.signal;
  expect(signal?.aborted).toBe(false);

  rerender(<RepairTaskWorkspace context={{ ...context, scopeKey: 'u2:wf', userId: 'u2' }} taskId="t" canEdit />);
  expect(signal?.aborted).toBe(true);
  expect(await screen.findByRole('button', { name: '重试派发' })).toBeEnabled();
  await act(async () => acknowledge({ ok: true }));
  expect(taskRead).toHaveBeenCalledTimes(2);
  expect(taskRead).toHaveBeenLastCalledWith('wf', 't', 'u2', 1, expect.any(AbortSignal));
  expect(screen.queryByText(/已收到重试派发回执/)).not.toBeInTheDocument();
  expect(write).toHaveBeenCalledTimes(1);
});
