/** @jest-environment jsdom */
import type { TaskEscortParityContext, TaskEscortWorkflowSummary } from '@/domain/taskEscortParity/types';
import { useWorkflowCreation } from '@/hooks/taskEscortParity/useWorkflowCreation';
import { useWorkflowCreationAi } from '@/hooks/taskEscortParity/useWorkflowCreationAi';
import { useWorkflowCreationBots } from '@/hooks/taskEscortParity/useWorkflowCreationBots';
import { WorkflowCreationDialog } from '@/pages/TaskEscort/parity/WorkflowCreationDialog';
import { workflowAuthoringService } from '@/services/taskEscortParity/workflowAuthoringService';
import { workflowCreationPermissionService } from '@/services/taskEscortParity/workflowCreationPermissionService';
import '@testing-library/jest-dom';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';

jest.mock('@/hooks/taskEscortParity/useWorkflowCreationBots', () => ({ useWorkflowCreationBots: jest.fn() }));
jest.mock('@/hooks/taskEscortParity/useWorkflowCreationAi', () => ({ useWorkflowCreationAi: jest.fn() }));
jest.mock('@/services/taskEscortParity/workflowCreationPermissionService', () => ({
  workflowCreationPermissionService: { grant: jest.fn() },
}));
jest.mock('@/services/taskEscortParity/workflowAuthoringService', () => ({
  workflowAuthoringService: {
    createBlank: jest.fn(), createFromExisting: jest.fn(), createFromSpec: jest.fn(),
    readClonePreview: jest.fn(),
  },
}));
const service = jest.mocked(workflowAuthoringService);
const grant = jest.mocked(workflowCreationPermissionService.grant);
const botHook = jest.mocked(useWorkflowCreationBots);
const aiHook = jest.mocked(useWorkflowCreationAi);
const spec = { id: 'new-flow', title: 'New', version: '1.0.0', nodes: [{ id: 'start', executor: { type: 'done' } }] };
const authorizedWorkflows: TaskEscortWorkflowSummary[] = [
  { id: 'source', title: 'Source', runCount: null, lastStatus: null, ownerId: 'source-owner' },
];
const emptyWorkflows: TaskEscortWorkflowSummary[] = [];
const makeContext = (overrides: Partial<TaskEscortParityContext> = {}): TaskEscortParityContext => ({
  scopeKey: 'unchanged-scope-key', spaceId: 'space-a', userId: 'requester', ready: false, creationReady: true,
  workflowId: '', workflow: null, query: {}, navigate: jest.fn(), refreshWorkflows: jest.fn(), ...overrides,
});
const botOptions = () => ({
  options: [{ id: 'bot-a', name: '发布助手' }, { id: 'bot-b', name: '审阅助手' }],
  loading: false, error: undefined as string | undefined, ready: true, retry: jest.fn(),
});
const aiState = () => ({
  token: {}, phase: 'preview' as const, job: null, candidate: spec, appliedSpec: spec,
  error: '', recoveryJob: null, prompt: 'Generate a workflow', busy: false, validationRetry: false,
  source: { data: spec, error: null, loading: false, refresh: jest.fn() },
  generate: jest.fn(async () => undefined), cancel: jest.fn(), changePrompt: jest.fn(), apply: jest.fn(),
});
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function fill(result: { current: ReturnType<typeof useWorkflowCreation> }) {
  act(() => result.current.update({ workflowId: 'new-flow', title: 'New', botId: 'bot-a' }));
}
Element.prototype.hasPointerCapture ??= () => false;
Element.prototype.scrollIntoView ??= () => undefined;
async function fillDialog() {
  fireEvent.change(screen.getByRole('textbox', { name: '工作流 ID' }), { target: { value: 'new-flow' } });
  fireEvent.change(screen.getByRole('textbox', { name: '工作流名称' }), { target: { value: 'New' } });
  fireEvent.keyDown(screen.getByRole('combobox', { name: '当前空间 Bot' }), { key: 'Enter' });
  fireEvent.click(await screen.findByRole('option', { name: /发布助手.*bot-a/ }));
}
beforeEach(() => {
  jest.clearAllMocks();
  botHook.mockReturnValue(botOptions());
  aiHook.mockReturnValue(aiState());
  service.createBlank.mockResolvedValue(spec);
  service.createFromSpec.mockResolvedValue(spec);
  service.createFromExisting.mockResolvedValue({
    targetWorkflowId: spec.id, targetPackId: spec.id, sourceWorkflowId: 'source', sourcePackId: 'source',
    sourceTitle: 'Source', baseCommit: 'a'.repeat(40), scriptCount: 0, branch: 'saved/new-flow', commit: 'b'.repeat(40),
  });
  grant.mockResolvedValue(undefined);
});

it.each(['blank', 'existing', 'ai'] as const)(
  'creates then grants the edited target using the original requester in %s mode', async (source) => {
    const context = makeContext();
    const onCreated = jest.fn();
    const waiting = deferred<void>();
    grant.mockReturnValueOnce(waiting.promise);
    const { result } = renderHook(() => useWorkflowCreation(context, onCreated));
    expect(result.current.form).toMatchObject({ botOwnerId: 'requester', botId: '' });
    fill(result);
    act(() => result.current.update({ source, sourceWorkflowId: 'source', botOwnerId: ' employee-42 ' }));
    let submitting!: Promise<void>;
    act(() => { submitting = result.current.submit(); void result.current.submit(); });
    await act(async () => undefined);
    const create = source === 'blank' ? service.createBlank : source === 'ai' ? service.createFromSpec : service.createFromExisting;
    expect(create).toHaveBeenCalledTimes(1);
    expect(create.mock.calls[0][1]).toEqual({ user_id: 'requester' });
    expect(grant).toHaveBeenCalledWith('new-flow', { botOwnerId: 'employee-42', botId: 'bot-a' }, 'requester', expect.any(AbortSignal));
    expect(create.mock.invocationCallOrder[0]).toBeLessThan(grant.mock.invocationCallOrder[0]);
    expect(result.current.pendingGrant).toBeTruthy();
    expect(result.current.formLocked).toBe(true);
    expect(context.navigate).not.toHaveBeenCalled();
    expect(context.refreshWorkflows).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
    await act(async () => { waiting.resolve(); await submitting; });
    expect(context.navigate).toHaveBeenCalledTimes(1);
    expect(context.refreshWorkflows).toHaveBeenCalledTimes(1);
    expect(onCreated).toHaveBeenCalledTimes(1);
    await act(async () => result.current.submit());
    expect(create).toHaveBeenCalledTimes(1);
    expect(grant).toHaveBeenCalledTimes(1);
    expect(result.current.canSubmit).toBe(false);
    expect(result.current.formLocked).toBe(true);
  },
);

it.each([
  Object.assign(new Error('forbidden'), { status: 403 }),
  Object.assign(new Error('conflict'), { status: 409 }),
  Object.assign(new Error('network lost'), { creationUncertain: true }),
  Object.assign(new Error('upstream unavailable'), { status: 503 }),
])('never grants an unsuccessful or uncertain create: %s', async (error) => {
  service.createBlank.mockRejectedValueOnce(error);
  const { result } = renderHook(() => useWorkflowCreation(makeContext()));
  fill(result);
  await act(async () => result.current.submit());
  expect(grant).not.toHaveBeenCalled();
  expect(result.current.pendingGrant).toBeFalsy();
});

it('does not grant an unverified workflow identity', async () => {
  service.createBlank.mockResolvedValueOnce({ ...spec, id: 'wrong-flow' });
  const { result } = renderHook(() => useWorkflowCreation(makeContext()));
  fill(result);
  await act(async () => result.current.submit());
  expect(grant).not.toHaveBeenCalled();
  expect(result.current.uncertain).toBe(true);
});

it.each(['blank', 'existing', 'ai'] as const)(
  'retains the confirmed %s workflow and retries only its captured grant after network and readback failures', async (source) => {
    grant.mockRejectedValueOnce(new Error('network failed: private upstream body'))
      .mockRejectedValueOnce(new Error('permission readback did not match: private upstream body'));
    const context = makeContext({ openCreatedWorkflow: jest.fn() });
    const ai = aiState();
    aiHook.mockReturnValue(ai);
    const { result, rerender } = renderHook(() => useWorkflowCreation(context));
    fill(result);
    act(() => result.current.update({ source, sourceWorkflowId: 'source', botOwnerId: 'employee' }));
    const oldSubmit = result.current.submit;
    const oldUpdate = result.current.update;
    const oldAi = result.current.ai;
    await act(async () => oldSubmit());
    expect(result.current.error).toMatch(/工作流已创建，授权未完成/);
    expect(result.current.error).not.toMatch(/private|upstream|readback/);
    expect(result.current.uncertain).toBe(false);
    expect(result.current.formLocked).toBe(true);
    act(() => {
      oldUpdate({ botOwnerId: 'other-owner', botId: 'bot-b', workflowId: 'other-flow', source: 'blank' });
      oldAi.changePrompt('changed'); oldAi.apply(); oldAi.cancel(); oldAi.source.refresh();
      void oldAi.generate();
    });
    expect(result.current.form).toMatchObject({ botOwnerId: 'employee', botId: 'bot-a', workflowId: 'new-flow', source });
    expect(ai.changePrompt).not.toHaveBeenCalled();
    expect(ai.generate).not.toHaveBeenCalled();
    expect(ai.apply).not.toHaveBeenCalled();
    expect(ai.cancel).not.toHaveBeenCalled();
    expect(ai.source.refresh).not.toHaveBeenCalled();
    // A catalog outage must not force another create or change the captured target.
    botHook.mockReturnValue({ ...botOptions(), options: [], ready: false, error: 'catalog unavailable' });
    rerender();
    expect(result.current.canSubmit).toBe(true);
    await act(async () => oldSubmit());
    expect(result.current.error).toMatch(/工作流已创建，授权未完成/);
    expect(context.openCreatedWorkflow).not.toHaveBeenCalled();
    await act(async () => { await result.current.submit(); await oldSubmit(); });
    expect(service.createBlank.mock.calls.length + service.createFromExisting.mock.calls.length + service.createFromSpec.mock.calls.length).toBe(1);
    expect(grant).toHaveBeenCalledTimes(3);
    for (const call of grant.mock.calls) expect(call.slice(0, 3)).toEqual(['new-flow', { botOwnerId: 'employee', botId: 'bot-a' }, 'requester']);
    expect(context.openCreatedWorkflow).toHaveBeenCalledTimes(1);
    expect(context.refreshWorkflows).not.toHaveBeenCalled();
  },
);

it.each(['scopeKey', 'spaceId', 'userId'] as const)(
  'aborts a create and ignores late success before grant when only %s changes and readiness stays true', async (field) => {
    const pending = deferred<typeof spec>();
    service.createBlank.mockReturnValueOnce(pending.promise);
    const first = makeContext();
    const onCreated = jest.fn();
    const { result, rerender } = renderHook(({ context }) => useWorkflowCreation(context, onCreated), { initialProps: { context: first } });
    fill(result);
    let submitting!: Promise<void>;
    act(() => { submitting = result.current.submit(); });
    const signal = service.createBlank.mock.calls[0][2]!;
    const second = makeContext({ [field]: 'changed' });
    rerender({ context: second });
    expect(signal.aborted).toBe(true);
    expect(result.current.form).toMatchObject({ workflowId: '', botId: '', botOwnerId: second.userId });
    await act(async () => { pending.resolve(spec); await submitting; });
    expect(grant).not.toHaveBeenCalled();
    expect(first.navigate).not.toHaveBeenCalled();
    expect(second.navigate).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
  },
);

it.each(['scopeKey', 'spaceId', 'userId'] as const)(
  'aborts and ignores late grant success or failure on %s', async (field) => {
    const pending = deferred<void>();
    grant.mockReturnValueOnce(pending.promise);
    const context = makeContext();
    const onCreated = jest.fn();
    const { result, rerender } = renderHook(({ current }) => useWorkflowCreation(current, onCreated), { initialProps: { current: context } });
    fill(result);
    let submitting!: Promise<void>;
    act(() => { submitting = result.current.submit(); });
    await act(async () => undefined);
    const signal = grant.mock.calls[0][3];
    rerender({ current: makeContext({ [field]: 'changed' }) });
    expect(signal.aborted).toBe(true);
    await act(async () => {
      if (field === 'spaceId') pending.reject(new Error('late private error'));
      else pending.resolve();
      await submitting;
    });
    expect(context.navigate).not.toHaveBeenCalled();
    expect(context.refreshWorkflows).not.toHaveBeenCalled();
    expect(onCreated).not.toHaveBeenCalled();
    expect(result.current.pendingGrant).toBeFalsy();
    expect(result.current.error).toBe('');
    expect(result.current.formLocked).toBe(false);
  },
);

it('aborts and ignores late grant success after close', async () => {
  const pending = deferred<void>();
  grant.mockReturnValueOnce(pending.promise);
  const context = makeContext();
  const onCreated = jest.fn();
  const { result, unmount } = renderHook(() => useWorkflowCreation(context, onCreated));
  fill(result);
  let submitting!: Promise<void>;
  act(() => { submitting = result.current.submit(); });
  await act(async () => undefined);
  const signal = grant.mock.calls[0][3];
  unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => { pending.resolve(); await submitting; });
  expect(context.navigate).not.toHaveBeenCalled();
  expect(context.refreshWorkflows).not.toHaveBeenCalled();
  expect(onCreated).not.toHaveBeenCalled();
});

it.each(['', '  ', '*', 'employee*', 'employee?', 'employee\n', 'employee\u007f', 'employee\u0085', 'employee\u200b', 'employee\u2028'])('rejects invalid grant owner %j before creating', async (botOwnerId) => {
  const { result } = renderHook(() => useWorkflowCreation(makeContext()));
  fill(result);
  act(() => result.current.update({ botOwnerId }));
  expect(result.current.canSubmit).toBe(false);
  await act(async () => result.current.submit());
  expect(service.createBlank).not.toHaveBeenCalled();
});

it('requires explicit current-space selection, invalidates removed options, and never infers spaceId from scopeKey', async () => {
  const context = makeContext();
  const { result, rerender } = renderHook(({ current }) => useWorkflowCreation(current), { initialProps: { current: context } });
  act(() => result.current.update({ workflowId: 'new-flow', title: 'New' }));
  expect(result.current.form.botId).toBe('');
  expect(result.current.canSubmit).toBe(false);
  act(() => result.current.update({ botId: 'not-in-this-space' }));
  expect(result.current.canSubmit).toBe(false);
  act(() => result.current.update({ botId: 'bot-a' }));
  expect(result.current.canSubmit).toBe(true);
  const oldSubmit = result.current.submit;
  botHook.mockReturnValue({ ...botOptions(), options: [{ id: 'bot-b', name: '审阅助手' }] });
  rerender({ current: context });
  expect(result.current.canSubmit).toBe(false);
  await act(async () => { await oldSubmit(); await result.current.submit(); });
  expect(service.createBlank).not.toHaveBeenCalled();
  botHook.mockReturnValue(botOptions());
  rerender({ current: makeContext({ spaceId: undefined }) });
  fill(result);
  expect(result.current.canSubmit).toBe(false);
  expect(botHook).toHaveBeenLastCalledWith(expect.objectContaining({ spaceId: undefined }));
});

it.each([
  { loading: true }, { error: 'catalog failed' }, { ready: false }, { options: [] },
])('blocks new create while Bot availability is %j', async (overrides) => {
  botHook.mockReturnValue({ ...botOptions(), ...overrides });
  const { result } = renderHook(() => useWorkflowCreation(makeContext()));
  fill(result);
  expect(result.current.canSubmit).toBe(false);
  await act(async () => result.current.submit());
  expect(service.createBlank).not.toHaveBeenCalled();
  expect(grant).not.toHaveBeenCalled();
});

it('renders the common required fields below AI content, freezes every control, and retries without closing early', async () => {
  const context = makeContext();
  const onClose = jest.fn();
  const pending = deferred<void>();
  grant.mockRejectedValueOnce(new Error('private body')).mockReturnValueOnce(pending.promise);
  render(<WorkflowCreationDialog context={context} workflows={authorizedWorkflows} onClose={onClose} initialSource="ai" />);
  expect(screen.getByRole('textbox', { name: '工号' })).toHaveValue('requester');
  expect(screen.getByRole('textbox', { name: '工号' })).toBeRequired();
  expect(screen.getByRole('combobox', { name: '当前空间 Bot' })).toHaveAttribute('aria-required', 'true');
  expect(screen.getByText('默认授予查看、执行、编辑权限')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Source source' })).toBeEnabled();
  expect(screen.getByRole('region', { name: 'AI 工作流助手' }).compareDocumentPosition(screen.getByRole('textbox', { name: '工号' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await fillDialog();
  fireEvent.click(screen.getByRole('button', { name: '创建' }));
  const retry = await screen.findByRole('button', { name: '重试授权' });
  expect(screen.getByRole('alert')).toHaveTextContent('工作流已创建，授权未完成');
  for (const name of ['工号', '工作流 ID', '工作流名称', '描述你的工作流需求']) expect(screen.getByRole('textbox', { name })).toBeDisabled();
  expect(screen.getByRole('combobox', { name: '当前空间 Bot' })).toBeDisabled();
  for (const name of ['空白工作流', '基于已有工作流', 'AI 生成', 'Source source', '生成 YAML 草稿', '已应用到创建表单']) expect(screen.getByRole('button', { name })).toBeDisabled();
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.click(retry);
  fireEvent.click(retry);
  expect(grant).toHaveBeenCalledTimes(2);
  expect(context.navigate).not.toHaveBeenCalled();
  await act(async () => pending.resolve());
  expect(context.navigate).toHaveBeenCalledTimes(1);
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(service.createFromSpec).toHaveBeenCalledTimes(1);
});

it('shows loading, empty, error/retry and unresolved-space Bot states without selecting a fallback', () => {
  const context = makeContext();
  const options = botOptions();
  botHook.mockReturnValue({ ...options, loading: true, ready: false });
  const { rerender } = render(<WorkflowCreationDialog context={context} workflows={emptyWorkflows} onClose={jest.fn()} />);
  expect(screen.getByRole('status')).toHaveTextContent('正在加载当前空间 Bot');
  expect(screen.getByRole('combobox', { name: '当前空间 Bot' })).toBeDisabled();
  botHook.mockReturnValue({ ...options, options: [] });
  rerender(<WorkflowCreationDialog context={context} workflows={emptyWorkflows} onClose={jest.fn()} />);
  expect(screen.getByText('当前空间暂无可选 Bot')).toBeInTheDocument();
  botHook.mockReturnValue({ ...options, ready: false, error: '读取当前空间 Bot 失败' });
  rerender(<WorkflowCreationDialog context={context} workflows={emptyWorkflows} onClose={jest.fn()} />);
  expect(screen.getByRole('alert')).toHaveTextContent('读取当前空间 Bot 失败');
  fireEvent.click(screen.getByRole('button', { name: '重试加载 Bot' }));
  expect(options.retry).toHaveBeenCalledTimes(1);
  botHook.mockReturnValue({ ...options, ready: false });
  rerender(<WorkflowCreationDialog context={makeContext({ spaceId: undefined })} workflows={emptyWorkflows} onClose={jest.fn()} />);
  expect(screen.getByText('请先加载当前空间及用户身份。')).toBeInTheDocument();
  expect(screen.getByRole('combobox', { name: '当前空间 Bot' })).toHaveTextContent('请选择当前空间 Bot');
});

it('invalidates a selected Bot visibly when current options change', async () => {
  const context = makeContext();
  const { rerender } = render(<WorkflowCreationDialog context={context} workflows={emptyWorkflows} onClose={jest.fn()} />);
  await fillDialog();
  expect(screen.getByRole('button', { name: '创建' })).toBeEnabled();
  botHook.mockReturnValue({ ...botOptions(), options: [{ id: 'bot-b', name: '审阅助手' }] });
  rerender(<WorkflowCreationDialog context={context} workflows={emptyWorkflows} onClose={jest.fn()} />);
  expect(screen.getByText('所选 Bot 已不在当前空间列表中，请重新选择。')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '创建' })).toBeDisabled();
});

it('keeps callbacks fenced after close, including a retained submit after a confirmed pending grant', async () => {
  grant.mockRejectedValueOnce(new Error('network lost'));
  const { result, unmount } = renderHook(() => useWorkflowCreation(makeContext()));
  fill(result);
  await act(async () => result.current.submit());
  const old = result.current;
  unmount();
  await act(async () => {
    old.update({ workflowId: 'changed' });
    old.ai.changePrompt('changed');
    await old.ai.generate();
    await old.submit();
  });
  expect(grant).toHaveBeenCalledTimes(1);
  expect(service.createBlank).toHaveBeenCalledTimes(1);
});

it('never revives a previous create when explicit space changes A→B→A with the same readiness', async () => {
  const pending = deferred<typeof spec>();
  service.createBlank.mockReturnValueOnce(pending.promise);
  const context = makeContext();
  const { result, rerender } = renderHook(({ current }) => useWorkflowCreation(current), { initialProps: { current: context } });
  fill(result);
  let submitting!: Promise<void>;
  act(() => { submitting = result.current.submit(); });
  rerender({ current: makeContext({ spaceId: 'space-b' }) });
  rerender({ current: context });
  await act(async () => { pending.resolve(spec); await submitting; });
  expect(grant).not.toHaveBeenCalled();
  expect(context.navigate).not.toHaveBeenCalled();
  expect(result.current.form.workflowId).toBe('');
});
