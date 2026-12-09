/** @jest-environment jsdom */
import type { Snapshot } from '@/domain/taskEscortParity/evolutionTypes';
import type { RepairCandidates, RepairItem } from '@/domain/taskEscortParity/repairTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { IssuePage } from '@/pages/TaskEscort/parity/evolution/IssuePage';
import { evolutionService } from '@/services/taskEscortParity/evolutionService';
import { repairGenerationFailure, repairService } from '@/services/taskEscortParity/repairService';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

jest.mock('@/services/taskEscortParity/evolutionService', () => ({
  evolutionService: { access: jest.fn(), groups: jest.fn() },
}));
jest.mock('@/services/taskEscortParity/repairService', () => ({
  repairService: { candidates: jest.fn(), create: jest.fn(), lookup: jest.fn() },
  repairGenerationFailure: jest.fn(),
}));

const access = jest.mocked(evolutionService.access);
const groups = jest.mocked(evolutionService.groups);
const repair = jest.mocked(repairService);
const generationFailure = jest.mocked(repairGenerationFailure);
const workflowId = 'wf';
const userId = 'u';
const taskId = 'repair-42';
const verifiedReceipt = { taskId, revision: 1 };
const inputDigest = 'a'.repeat(64);
const selectionDigest = 'b'.repeat(64);
const deployment = {
  kind: 'deployment',
  workflowId,
  workflowVersion: 7,
  deployNumber: 23,
  configDigest: 'c'.repeat(64),
};
const activeSnapshot: Snapshot = { status: 'resolved', snapshot: deployment };
const generateName = '生成优化任务';
const confirmName = '确认生成优化任务';
const reconcileName = '核对生成请求';
const retryName = '重试原生成请求';
const instructionsLabel = '修复要求（选填）';
const missingResponse = new Error('生成响应丢失');
const legacyCapabilities = { generation: true, diff: true, publication: true, reason: null };
const reviewedCapabilities = { ...legacyCapabilities, reviewedGeneration: true };
let testScope = 0;

function workspace(id = workflowId): TaskEscortParityContext {
  return {
    scopeKey: `${userId}:${id}:${testScope}`,
    userId,
    workflowId: id,
    ready: true,
    workflow: null,
    query: {},
    navigate: jest.fn(),
    refreshWorkflows: jest.fn(),
  };
}

function candidate(itemId: string, patch: Partial<RepairItem> = {}): RepairItem {
  return {
    workflowId,
    itemId,
    groupKey: 'timeout',
    proposalKey: `proposal-${itemId}`,
    contentRevision: 1,
    previousItemId: null,
    proposal: { summary: `待审阅的建议 ${itemId}` },
    instruction: '更新超时错误处理',
    sources: [],
    state: 'pending',
    stateVersion: 1,
    sourceAvailable: true,
    activeTaskId: null,
    selectionDigest,
    ...patch,
  };
}

function respondWithCandidates(items: RepairItem[], overrides: Partial<RepairCandidates> = {}) {
  repair.candidates.mockImplementation(async (id, _user, query) => ({
    workflowId: id,
    inputDigest,
    items: query.state === 'pending' ? items : [],
    tasks: [],
    capabilities: reviewedCapabilities,
    activeSnapshot: { ...activeSnapshot, snapshot: { ...deployment, workflowId: id } },
    includeHistorical: false,
    facets: { nodes: [], failureModes: [] },
    counts: { pending: items.length, all: items.length },
    page: { page: 1, pageSize: 20, total: query.state === 'pending' ? items.length : 0, totalPages: 1 },
    limits: { maxItems: 10, maxRequestBytes: 16_384 },
    canEdit: true,
    ...overrides,
  }));
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

async function openGeneration() {
  const previousCreates = repair.create.mock.calls.length;
  const trigger = await screen.findByRole('button', { name: generateName });
  await waitFor(() => expect(trigger).toBeEnabled());
  await act(async () => {
    fireEvent.click(trigger);
  });
  const dialog = within(await screen.findByRole('dialog'));
  expect(repair.create).toHaveBeenCalledTimes(previousCreates);
  return dialog;
}

async function selectForGeneration(itemId: string) {
  const dialog = await openGeneration();
  const checkbox = await dialog.findByRole('checkbox', { name: `选择建议 ${itemId}` });
  fireEvent.click(checkbox);
  expect(checkbox).toBeChecked();
  const confirm = dialog.getByRole('button', { name: confirmName });
  expect(confirm).toBeEnabled();
  return { dialog, confirm };
}

function expectNoEnabledButton(button: HTMLElement | null) {
  if (button) expect(button).toBeDisabled();
}

function expectTaskNavigation(context: TaskEscortParityContext) {
  expect(context.navigate).toHaveBeenCalledTimes(1);
  expect(jest.mocked(context.navigate).mock.calls[0]).toStrictEqual([
    'issues',
    {
      repairTaskId: taskId,
      issueSignature: undefined,
      analysisId: undefined,
      runId: undefined,
      issueTab: undefined,
      issueScope: undefined,
      issueSnapshot: undefined,
    },
  ]);
}

beforeEach(() => {
  testScope += 1;
  jest.resetAllMocks();
  access.mockImplementation(async (id) => ({ workflowId: id, canView: true, canEdit: true }));
  groups.mockResolvedValue({
    groups: [],
    facets: { nodes: [], modes: [] },
    page: { page: 1, pageSize: 10, total: 0, totalPages: 1 },
  });
  respondWithCandidates([candidate('eligible')]);
  generationFailure.mockReturnValue({ outcome: 'unknown', message: '生成响应丢失' });
});

it('opens a read-only candidate query with zero issues and offers no enabled confirmation for zero candidates', async () => {
  respondWithCandidates([]);
  const context = workspace();
  render(<IssuePage context={context} />);
  expect(await screen.findByText('当前版本暂无问题')).toBeInTheDocument();

  expect(await screen.findByRole('region', { name: '服务端修复能力' })).toHaveTextContent('审核后生成 可用');
  const dialog = await openGeneration();

  expect(repair.candidates).toHaveBeenCalledWith(
    workflowId,
    userId,
    expect.objectContaining({ versionScope: 'current', state: 'pending', includeHistorical: false }),
    expect.any(AbortSignal),
  );
  expect(await dialog.findByText('当前生效部署暂无待处理的修复建议')).toBeInTheDocument();
  expect(dialog.queryByRole('checkbox', { name: /^选择建议 / })).not.toBeInTheDocument();
  expectNoEnabledButton(dialog.queryByRole('button', { name: confirmName }));
  expect(repair.create).not.toHaveBeenCalled();
  expect(context.navigate).not.toHaveBeenCalled();
});

it('distinguishes a configured legacy generation service from the unavailable reviewed write', async () => {
  respondWithCandidates([], { capabilities: { ...legacyCapabilities, publication: false } });
  render(<IssuePage context={workspace()} />);

  const capabilities = await screen.findByRole('region', { name: '服务端修复能力' });
  expect(capabilities).toHaveTextContent('生成服务 已配置');
  expect(capabilities).toHaveTextContent('审核后生成 未接入');
  expect(capabilities).toHaveTextContent('发布 不可用');
  expect(screen.getByRole('button', { name: generateName })).toBeDisabled();
  expect(repair.create).not.toHaveBeenCalled();
});

it('does not expose generation or read candidates without view access', async () => {
  access.mockResolvedValue({ workflowId, canView: false, canEdit: true });
  render(<IssuePage context={workspace()} />);

  expect(await screen.findByRole('alert')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: generateName })).not.toBeInTheDocument();
  expect(repair.candidates).not.toHaveBeenCalled();
  expect(repair.create).not.toHaveBeenCalled();
});

it.each<{
  reason: string;
  accessCanEdit?: boolean;
  overrides?: Partial<RepairCandidates>;
}>([
  { reason: 'workflow access is read-only', accessCanEdit: false },
  { reason: 'the candidate service denies edit access', overrides: { canEdit: false } },
  {
    reason: 'the generation capability is disabled',
    overrides: { capabilities: { ...reviewedCapabilities, generation: false, reason: '未配置生成' } },
  },
  { reason: 'an older host omits reviewed generation capability', overrides: { capabilities: legacyCapabilities } },
  {
    reason: 'the host explicitly disables reviewed generation',
    overrides: { capabilities: { ...reviewedCapabilities, reviewedGeneration: false } },
  },
  { reason: 'the active snapshot is unresolved', overrides: { activeSnapshot: { status: 'unresolved' } } },
  {
    reason: 'the resolved deployment number is not positive',
    overrides: { activeSnapshot: { ...activeSnapshot, snapshot: { ...deployment, deployNumber: 0 } } },
  },
  {
    reason: 'the active deployment belongs to another workflow',
    overrides: { activeSnapshot: { ...activeSnapshot, snapshot: { ...deployment, workflowId: 'other' } } },
  },
  {
    reason: 'the active deployment is missing its config digest',
    overrides: { activeSnapshot: { ...activeSnapshot, snapshot: { ...deployment, configDigest: undefined } } },
  },
  {
    reason: 'the active deployment config digest is invalid',
    overrides: { activeSnapshot: { ...activeSnapshot, snapshot: { ...deployment, configDigest: 'invalid-digest' } } },
  },
])('disables the generation button when $reason', async ({ accessCanEdit = true, overrides }) => {
  access.mockResolvedValue({ workflowId, canView: true, canEdit: accessCanEdit });
  respondWithCandidates([candidate('eligible')], overrides);
  await act(async () => {
    render(<IssuePage context={workspace()} />);
  });

  expect(repair.candidates).toHaveBeenCalled();
  const trigger = screen.getByRole('button', { name: generateName });
  expect(trigger).toBeDisabled();
  fireEvent.click(trigger);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(repair.create).not.toHaveBeenCalled();
});

it('cannot select or submit an otherwise eligible suggestion without a valid selection proof', async () => {
  respondWithCandidates([
    candidate('missing-proof', { selectionDigest: undefined }),
    candidate('invalid-proof', { selectionDigest: 'invalid-digest' }),
  ]);
  const context = workspace();
  render(<IssuePage context={context} />);

  const dialog = await openGeneration();
  for (const id of ['missing-proof', 'invalid-proof']) {
    const checkbox = await dialog.findByRole('checkbox', { name: `选择建议 ${id}` });
    expect(checkbox).toBeDisabled();
    fireEvent.click(checkbox);
    expect(checkbox).not.toBeChecked();
  }
  const confirm = dialog.queryByRole('button', { name: confirmName });
  expectNoEnabledButton(confirm);
  if (confirm) fireEvent.click(confirm);
  expect(repair.create).not.toHaveBeenCalled();
  expect(context.navigate).not.toHaveBeenCalled();
});

it('submits only an eligible server item exactly once and navigates only after the service returns a verified receipt', async () => {
  respondWithCandidates([
    candidate('eligible'),
    candidate('processing', { state: 'processing' }),
    candidate('missing-source', { sourceAvailable: false }),
    candidate('unconfirmed-source', { sourceAvailable: undefined }),
    candidate('occupied', { activeTaskId: 'existing-task' }),
  ]);
  const pending = deferred<typeof verifiedReceipt>();
  repair.create.mockReturnValue(pending.promise);
  const context = workspace();
  render(<IssuePage context={context} />);

  const dialog = await openGeneration();
  expectNoEnabledButton(dialog.queryByRole('button', { name: confirmName }));
  for (const id of ['processing', 'missing-source', 'unconfirmed-source', 'occupied']) {
    expectNoEnabledButton(dialog.queryByRole('checkbox', { name: `选择建议 ${id}` }));
  }
  fireEvent.click(await dialog.findByRole('checkbox', { name: '选择建议 eligible' }));
  fireEvent.change(dialog.getByRole('textbox', { name: instructionsLabel }), {
    target: { value: '仅更新超时后的恢复步骤' },
  });
  expect(repair.create).not.toHaveBeenCalled();
  const confirm = dialog.getByRole('button', { name: confirmName });
  expect(confirm).toBeEnabled();
  act(() => {
    fireEvent.click(confirm);
    fireEvent.click(confirm);
  });

  expect(repair.create).toHaveBeenCalledTimes(1);
  const [payload, actor, signal] = repair.create.mock.calls[0];
  expect(payload).toStrictEqual({
    workflowId,
    itemIds: ['eligible'],
    inputDigest,
    requestId: expect.stringMatching(/\S/),
    instructions: '仅更新超时后的恢复步骤',
    includeHistorical: false,
    targetSnapshotKey: '["deployment","wf",7,23]',
    targetConfigDigest: deployment.configDigest,
    selection: { eligible: selectionDigest },
  });
  expect(actor).toBe(userId);
  expect(signal).toBeInstanceOf(AbortSignal);
  expect(context.navigate).not.toHaveBeenCalled();
  await act(async () => pending.resolve(verifiedReceipt));
  expectTaskNavigation(context);
});

it('clears selections when a later candidate page has a different config digest at the same coordinates', async () => {
  const page = { page: 1, pageSize: 20, total: 21, totalPages: 2 };
  respondWithCandidates([candidate('eligible')], { page });
  render(<IssuePage context={workspace()} />);
  const { dialog, confirm } = await selectForGeneration('eligible');

  respondWithCandidates([candidate('next-page-item')], {
    page: { ...page, page: 2 },
    activeSnapshot: { ...activeSnapshot, snapshot: { ...deployment, configDigest: 'd'.repeat(64) } },
  });
  fireEvent.click(dialog.getByRole('button', { name: '下一页建议' }));

  expect(await dialog.findByText('建议来源或目标已变化，请重新选择。')).toBeInTheDocument();
  expect(dialog.getByText('已选 0 条建议')).toBeInTheDocument();
  expect(confirm).toBeDisabled();
  expect(repair.create).not.toHaveBeenCalled();
});

it('reconciles a lost response by request ID and opens the found task without another create', async () => {
  repair.create.mockRejectedValueOnce(missingResponse);
  repair.lookup.mockResolvedValueOnce(verifiedReceipt);
  const context = workspace();
  render(<IssuePage context={context} />);

  const { confirm } = await selectForGeneration('eligible');
  fireEvent.click(confirm);
  const reconcile = await screen.findByRole('button', { name: reconcileName });
  expect(generationFailure).toHaveBeenCalledWith(missingResponse);
  expectNoEnabledButton(screen.queryByRole('button', { name: confirmName }));
  expect(repair.lookup).not.toHaveBeenCalled();
  expect(context.navigate).not.toHaveBeenCalled();
  const [{ requestId, instructions }] = repair.create.mock.calls[0];
  expect(instructions).toBe('');
  fireEvent.click(reconcile);

  expect(repair.lookup).toHaveBeenCalledTimes(1);
  expect(repair.lookup).toHaveBeenCalledWith(workflowId, requestId, userId, expect.any(AbortSignal));
  await waitFor(() => expectTaskNavigation(context));
  expect(repair.create).toHaveBeenCalledTimes(1);
});

it('requires explicit retry after a null lookup and resends the frozen original request', async () => {
  repair.create.mockRejectedValueOnce(missingResponse);
  repair.create.mockResolvedValueOnce(verifiedReceipt);
  repair.lookup.mockResolvedValueOnce(null);
  const context = workspace();
  render(<IssuePage context={context} />);

  const { dialog, confirm } = await selectForGeneration('eligible');
  fireEvent.change(dialog.getByRole('textbox', { name: instructionsLabel }), {
    target: { value: '保留原修复范围' },
  });
  fireEvent.click(confirm);
  const reconcile = await screen.findByRole('button', { name: reconcileName });
  expect(screen.queryByRole('button', { name: retryName })).not.toBeInTheDocument();
  const [originalInput] = repair.create.mock.calls[0];
  expect(originalInput.selection).toStrictEqual({ eligible: selectionDigest });
  const original = JSON.parse(JSON.stringify(originalInput));
  fireEvent.click(reconcile);

  const retry = await screen.findByRole('button', { name: retryName });
  expect(repair.lookup).toHaveBeenCalledWith(workflowId, original.requestId, userId, expect.any(AbortSignal));
  expect(repair.create).toHaveBeenCalledTimes(1);
  expectNoEnabledButton(screen.queryByRole('button', { name: confirmName }));
  expect(context.navigate).not.toHaveBeenCalled();
  fireEvent.click(retry);

  expect(repair.create).toHaveBeenCalledTimes(2);
  const [retried, actor, signal] = repair.create.mock.calls[1];
  expect(retried).toStrictEqual(original);
  expect(actor).toBe(userId);
  expect(signal).toBeInstanceOf(AbortSignal);
  await waitFor(() => expectTaskNavigation(context));
});

it('keeps the original request locked and recoverable when a retry is definitively rejected after a lost response', async () => {
  const retryRejection = new Error('建议来源已变化');
  generationFailure.mockImplementation((error) =>
    error === retryRejection
      ? { outcome: 'rejected', message: retryRejection.message }
      : { outcome: 'unknown', message: missingResponse.message },
  );
  repair.create.mockRejectedValueOnce(missingResponse).mockRejectedValueOnce(retryRejection);
  repair.lookup.mockResolvedValueOnce(null).mockResolvedValueOnce(verifiedReceipt);
  const workflowTitle = '配送异常诊断';
  const context = {
    ...workspace(),
    workflow: { id: workflowId, title: workflowTitle, runCount: null, lastStatus: null, ownerId: null },
  };
  render(<IssuePage context={context} />);
  const trigger = await screen.findByRole('button', { name: generateName });
  const { confirm } = await selectForGeneration('eligible');
  fireEvent.click(confirm);

  const firstLookup = await screen.findByRole('button', { name: reconcileName });
  const original = JSON.parse(JSON.stringify(repair.create.mock.calls[0][0]));
  expect(original.selection).toStrictEqual({ eligible: selectionDigest });
  fireEvent.click(firstLookup);
  const retry = await screen.findByRole('button', { name: retryName });
  expect(repair.create).toHaveBeenCalledTimes(1);
  fireEvent.click(retry);

  const secondLookup = await screen.findByRole('button', { name: reconcileName });
  expect(generationFailure).toHaveBeenNthCalledWith(1, missingResponse);
  expect(generationFailure).toHaveBeenNthCalledWith(2, retryRejection);
  expect(repair.create).toHaveBeenCalledTimes(2);
  expect(repair.create.mock.calls[1]).toStrictEqual([original, userId, expect.any(AbortSignal)]);
  expect(screen.getByText(/^原提交目标：/)).toHaveTextContent(workflowTitle);
  expect(screen.getByText(/^原选建议：/)).toHaveTextContent('eligible');
  expect(trigger).toBeDisabled();
  expectNoEnabledButton(screen.queryByRole('button', { name: confirmName }));
  expect(context.navigate).not.toHaveBeenCalled();

  fireEvent.click(secondLookup);
  await waitFor(() => expectTaskNavigation(context));
  expect(repair.lookup.mock.calls).toStrictEqual([
    [workflowId, original.requestId, userId, expect.any(AbortSignal)],
    [workflowId, original.requestId, userId, expect.any(AbortSignal)],
  ]);
  expect(repair.create).toHaveBeenCalledTimes(2);
});

it('restores an unresolved request after leaving and returning to the same issue page scope', async () => {
  repair.create.mockRejectedValueOnce(missingResponse);
  repair.lookup.mockResolvedValueOnce(verifiedReceipt);
  const outgoing = workspace();
  const firstPage = render(<IssuePage context={outgoing} />);

  const { confirm } = await selectForGeneration('eligible');
  fireEvent.click(confirm);
  await screen.findByRole('button', { name: reconcileName });
  const [{ requestId }] = repair.create.mock.calls[0];
  firstPage.unmount();

  const returning = workspace();
  render(<IssuePage context={returning} />);
  const reconcile = await screen.findByRole('button', { name: reconcileName });
  await waitFor(() => expect(reconcile).toBeEnabled());
  expect(screen.getByRole('button', { name: generateName })).toBeDisabled();
  expect(screen.getByText(/^原选建议：/)).toHaveTextContent('eligible');
  expect(repair.create).toHaveBeenCalledTimes(1);
  expect(repair.lookup).not.toHaveBeenCalled();
  expect(returning.navigate).not.toHaveBeenCalled();
  fireEvent.click(reconcile);

  await waitFor(() => expectTaskNavigation(returning));
  expect(repair.lookup.mock.calls).toStrictEqual([[workflowId, requestId, userId, expect.any(AbortSignal)]]);
  expect(repair.create).toHaveBeenCalledTimes(1);
  expect(outgoing.navigate).not.toHaveBeenCalled();
});

it.each([
  {
    change: 'new deployment coordinates',
    snapshot: { ...deployment, workflowVersion: 8, deployNumber: 24 },
    targetSnapshotKey: '["deployment","wf",8,24]',
    newItemId: 'new-suggestion',
    newInputDigest: 'e'.repeat(64),
    newSelectionDigest: 'f'.repeat(64),
  },
  {
    change: 'only a new config digest at the same deployment coordinates',
    snapshot: { ...deployment, configDigest: 'd'.repeat(64) },
    targetSnapshotKey: '["deployment","wf",7,23]',
    newItemId: 'eligible',
    newInputDigest: inputDigest,
    newSelectionDigest: selectionDigest,
  },
])(
  'requires fresh review with $change without losing or retrying the old request',
  async ({ snapshot, targetSnapshotKey, newItemId, newInputDigest, newSelectionDigest }) => {
    const newReceipt = { taskId: 'repair-new-snapshot', revision: 1 };
    repair.create.mockRejectedValueOnce(missingResponse).mockResolvedValueOnce(newReceipt);
    repair.lookup.mockResolvedValueOnce(null).mockResolvedValueOnce(verifiedReceipt);
    const context = workspace();
    const firstPage = render(<IssuePage context={context} />);

    const firstReview = await selectForGeneration('eligible');
    fireEvent.change(firstReview.dialog.getByRole('textbox', { name: instructionsLabel }), {
      target: { value: '只修复旧版本的建议' },
    });
    fireEvent.click(firstReview.confirm);
    await screen.findByRole('button', { name: reconcileName });
    const [original] = repair.create.mock.calls[0];
    const { requestId: oldRequestId } = original;
    expect(original.targetSnapshotKey).toBe('["deployment","wf",7,23]');
    expect(original.targetConfigDigest).toBe(deployment.configDigest);
    firstPage.unmount();

    // A fresh read advertises a different target for the same workflow and recovery scope.
    respondWithCandidates([candidate(newItemId, { selectionDigest: newSelectionDigest })], {
      inputDigest: newInputDigest,
      activeSnapshot: { status: 'resolved', snapshot },
    });
    const currentPage = render(<IssuePage context={context} />);
    const reconcile = await screen.findByRole('button', { name: reconcileName });
    expect(reconcile).toBeEnabled();
    fireEvent.click(reconcile);

    const oldRetry = await screen.findByRole('button', { name: retryName });
    expect(await screen.findByText(/当前生效部署或配置已变化/)).toBeInTheDocument();
    expect(oldRetry).toBeDisabled();
    fireEvent.click(oldRetry);
    expect(screen.getByRole('button', { name: reconcileName })).toBeEnabled();
    expect(screen.getByText(/^原选建议：/)).toHaveTextContent('eligible');
    expect(repair.lookup.mock.calls).toStrictEqual([[workflowId, oldRequestId, userId, expect.any(AbortSignal)]]);
    expect(repair.create).toHaveBeenCalledTimes(1);
    expect(context.navigate).not.toHaveBeenCalled();

    const dialog = await openGeneration();
    expect(dialog.getByRole('textbox', { name: instructionsLabel })).toHaveValue('');
    const confirm = dialog.getByRole('button', { name: confirmName });
    expect(confirm).toBeDisabled();
    const checkbox = await dialog.findByRole('checkbox', { name: `选择建议 ${newItemId}` });
    expect(dialog.getByRole('button', { name: retryName })).toBeDisabled();
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);

    await waitFor(() => expect(context.navigate).toHaveBeenCalledTimes(1));
    expect(repair.create).toHaveBeenCalledTimes(2);
    const [newRequest, actor, signal] = repair.create.mock.calls[1];
    expect(newRequest).toStrictEqual({
      workflowId,
      itemIds: [newItemId],
      inputDigest: newInputDigest,
      requestId: expect.stringMatching(/\S/),
      instructions: '',
      includeHistorical: false,
      targetSnapshotKey,
      targetConfigDigest: snapshot.configDigest,
      selection: { [newItemId]: newSelectionDigest },
    });
    expect(newRequest.requestId).not.toBe(oldRequestId);
    expect(actor).toBe(userId);
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(context.navigate).toHaveBeenNthCalledWith(
      1,
      'issues',
      expect.objectContaining({ repairTaskId: newReceipt.taskId }),
    );
    currentPage.unmount();

    render(<IssuePage context={context} />);
    const checkOld = await screen.findByRole('button', { name: reconcileName });
    await waitFor(() => expect(checkOld).toBeEnabled());
    fireEvent.click(checkOld);

    await waitFor(() =>
      expect(context.navigate).toHaveBeenNthCalledWith(2, 'issues', expect.objectContaining({ repairTaskId: taskId })),
    );
    expect(repair.lookup.mock.calls).toStrictEqual([
      [workflowId, oldRequestId, userId, expect.any(AbortSignal)],
      [workflowId, oldRequestId, userId, expect.any(AbortSignal)],
    ]);
    expect(repair.create).toHaveBeenCalledTimes(2);
  },
);

it('aborts an in-flight create when the workflow changes and ignores a late successful receipt', async () => {
  const pending = deferred<typeof verifiedReceipt>();
  repair.create.mockReturnValue(pending.promise);
  const context = workspace();
  const { rerender } = render(<IssuePage context={context} />);
  const { confirm } = await selectForGeneration('eligible');
  fireEvent.click(confirm);
  expect(repair.create).toHaveBeenCalledTimes(1);
  const [, , signal] = repair.create.mock.calls[0];
  expect(signal.aborted).toBe(false);

  rerender(<IssuePage context={{ ...workspace('other'), navigate: context.navigate }} />);
  await waitFor(() => expect(signal.aborted).toBe(true));
  await waitFor(() => expect(screen.getByRole('button', { name: generateName })).toBeEnabled());
  await act(async () => pending.resolve(verifiedReceipt));

  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(context.navigate).not.toHaveBeenCalled();
  expect(repair.lookup).not.toHaveBeenCalled();
});

it('shows grouped suggestions as individually selectable originals without silently adding other members', async () => {
  const first = candidate('first');
  const second = candidate('second');
  respondWithCandidates([{ ...first, aggregation: { originals: [first, second] } }]);
  repair.create.mockResolvedValue(verifiedReceipt);
  render(<IssuePage context={workspace()} />);

  const { dialog, confirm } = await selectForGeneration('second');
  expect(dialog.getByRole('checkbox', { name: '选择建议 first' })).not.toBeChecked();
  fireEvent.click(confirm);
  await waitFor(() => expect(repair.create).toHaveBeenCalledTimes(1));
  expect(repair.create.mock.calls[0][0].itemIds).toEqual(['second']);
});
