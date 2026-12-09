/** @jest-environment jsdom */
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { ManagementAutomation } from '@/pages/TaskEscort/parity/management/ManagementAutomation';
import { backendRequest } from '@/services/backendApi/httpClient';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));

const context: TaskEscortParityContext = {
  scopeKey: 'space:editor',
  ready: true,
  userId: 'editor',
  workflowId: 'wf/a',
  workflow: null,
  query: {},
  navigate: jest.fn(),
  refreshWorkflows: jest.fn(),
};
const base = '/openapi/v1/harnessflow/api/task-guard/workflows/wf%2Fa';
const initialPolicy = {
  workflowId: context.workflowId,
  enabled: false,
  autoDraft: false,
  dailyConfigured: false,
  dailyTime: '09:00',
  executionEnvironment: 'prod',
  minimumImpact: 'medium',
  scopeVersion: 'legacy',
  timezone: 'Asia/Shanghai',
  source: 'default',
  version: 0,
  updatedAtMs: 0,
  notificationVersion: 4,
  notificationRecipients: ['owner-a'],
};
const initialBody = {
  enabled: false,
  autoDraft: false,
  dailyConfigured: false,
  dailyTime: '09:00',
  expectedVersion: 0,
};
const initialStatus = {
  workflowId: context.workflowId,
  schemaVersion: 'workflow-automation/v1',
  coverage: { total: 0, pending: 0, failed: 0, partial: 0, unknown: 0 },
  jobs: [],
  retryableJobs: [],
};
const request = jest.mocked(backendRequest);
const write = jest.fn<Promise<unknown>, []>();
const readPolicy = jest.fn<Promise<unknown>, []>();
const readStatus = jest.fn<Promise<unknown>, []>();
const readRecords = jest.fn<Promise<unknown>, [object | undefined]>();
let policy: typeof initialPolicy;

beforeAll(() => {
  HTMLElement.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  jest.resetAllMocks();
  policy = { ...initialPolicy };
  readPolicy.mockImplementation(async () => policy);
  readStatus.mockResolvedValue(initialStatus);
  readRecords.mockResolvedValue({ jobs: [], nextCursor: null });
  request.mockImplementation(async (url, options) => {
    if (options?.method === 'PUT' || options?.method === 'POST') return write() as Promise<never>;
    if (url === `${base}/auto-analysis`) return readPolicy() as Promise<never>;
    if (url === `${base}/automation-status`) return readStatus() as Promise<never>;
    if (url === `${base}/automation-records`) return readRecords(options?.params) as Promise<never>;
    throw new Error(`Unexpected request: ${url}`);
  });
});

function replyWithPolicy(changes: Partial<typeof initialPolicy>) {
  write.mockImplementationOnce(async () => {
    policy = { ...policy, ...changes, source: 'database' };
    return policy;
  });
}

function expectWrite(method: 'PUT' | 'POST', endpoint: 'auto-analysis' | 'automation-retry', data: object) {
  expect(request).toHaveBeenCalledWith(`${base}/${endpoint}`, {
    method,
    data,
    injectUserId: false,
    retryOnTransient: false,
    suppressErrorNotification: true,
    headers: { 'Content-Type': 'application/json', 'X-User-Id': 'editor', 'X-Workflow-Management-CSRF': '1' },
    signal: expect.any(AbortSignal),
  });
}

function deferred() {
  let resolve!: (value: unknown) => void;
  const promise = new Promise<unknown>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

async function choose(label: string, option: string) {
  fireEvent.keyDown(screen.getByRole('combobox', { name: label }), { key: 'ArrowDown' });
  fireEvent.click(await screen.findByRole('option', { name: option }));
}

const analysis = () => screen.getByRole('switch', { name: '自动分析' });
const draftSwitch = () => screen.getByRole('switch', { name: '自动生成优化草稿' });
const time = () => screen.getByLabelText('每日执行时间');
const recipients = () => screen.getByRole('textbox', { name: '通知人' });
const planSave = () => screen.getByRole('button', { name: '保存每日草稿计划' });
const noticeSave = () => screen.getByRole('button', { name: '保存通知人' });
const setTime = (value: string) => fireEvent.change(time(), { target: { value } });
const setRecipients = (value: string) => fireEvent.change(recipients(), { target: { value } });

it('writes environment and analysis changes immediately, without activating a schedule or saving a notification draft', async () => {
  replyWithPolicy({ executionEnvironment: 'pre', version: 1 });
  replyWithPolicy({ enabled: true, version: 2 });
  render(<ManagementAutomation context={context} />);
  await screen.findByRole('switch', { name: '自动分析' });
  setRecipients('unsaved-user');
  expect(write).not.toHaveBeenCalled();
  expect(time()).toBeDisabled();
  await choose('自动任务执行环境', '预发');
  expectWrite('PUT', 'auto-analysis', { ...initialBody, executionEnvironment: 'pre' });
  await waitFor(() => expect(analysis()).toBeEnabled());
  expect(screen.getByRole('combobox', { name: '自动任务执行环境' })).toHaveTextContent('预发');
  fireEvent.click(screen.getByRole('button', { name: '开启自动分析' }));
  expectWrite('PUT', 'auto-analysis', { ...initialBody, enabled: true, expectedVersion: 1 });
  await waitFor(() => expect(time()).toBeEnabled());
  expect(analysis()).toHaveAttribute('aria-checked', 'true');
  expect(screen.getByText('尚未启用')).toBeInTheDocument();
  expect(recipients()).toHaveValue('unsaved-user');
  expect(write).toHaveBeenCalledTimes(2);
  expect(readPolicy).toHaveBeenCalledTimes(3);
  expect(readStatus).not.toHaveBeenCalled();
  expect(readRecords).not.toHaveBeenCalled();
});

it('activates the edited plan and optimization atomically, but an existing draft toggle leaves later plan edits unsaved', async () => {
  policy.enabled = true;
  replyWithPolicy({ dailyConfigured: true, autoDraft: true, dailyTime: '10:30', minimumImpact: 'high', version: 1 });
  replyWithPolicy({ autoDraft: false, version: 2 });
  replyWithPolicy({ dailyTime: '11:15', minimumImpact: 'medium', version: 3 });
  render(<ManagementAutomation context={context} />);
  await screen.findByRole('switch', { name: '自动分析' });
  const activate = screen.getByRole('button', { name: '保存计划并开启自动优化' });
  setTime('');
  expect(planSave()).toBeDisabled();
  expect(activate).toBeDisabled();
  setTime('10:30');
  await choose('最低影响', '高等及以上');
  expect(screen.getByText(/将保存上方计划：每天 10:30（上海时间），高等及以上/)).toBeInTheDocument();
  expect(write).not.toHaveBeenCalled();
  fireEvent.click(activate);
  expectWrite('PUT', 'auto-analysis', {
    ...initialBody,
    enabled: true,
    dailyConfigured: true,
    autoDraft: true,
    dailyTime: '10:30',
    minimumImpact: 'high',
  });
  await waitFor(() => expect(draftSwitch()).toBeEnabled());
  setTime('11:15');
  await choose('最低影响', '中等及以上');
  fireEvent.click(draftSwitch());
  expectWrite('PUT', 'auto-analysis', {
    ...initialBody,
    enabled: true,
    dailyConfigured: true,
    autoDraft: false,
    dailyTime: '10:30',
    expectedVersion: 1,
  });
  await waitFor(() => expect(planSave()).toBeEnabled());
  expect(time()).toHaveValue('11:15');
  fireEvent.click(planSave());
  expectWrite('PUT', 'auto-analysis', {
    ...initialBody,
    enabled: true,
    dailyConfigured: true,
    autoDraft: false,
    dailyTime: '11:15',
    minimumImpact: 'medium',
    expectedVersion: 2,
  });
  await screen.findByText('每日草稿计划已保存');
  expect(write).toHaveBeenCalledTimes(3);
});

it('allows explicit scope opt-in even when a configured legacy plan displays the same time and impact', async () => {
  policy = { ...policy, dailyConfigured: true, enabled: true, version: 6 };
  replyWithPolicy({ scopeVersion: 'all-qualified/v1', version: 7 });
  render(<ManagementAutomation context={context} />);
  expect(await screen.findByRole('button', { name: '保存每日草稿计划' })).toBeEnabled();
  expect(write).not.toHaveBeenCalled();
  fireEvent.click(planSave());
  expectWrite('PUT', 'auto-analysis', {
    ...initialBody,
    enabled: true,
    dailyConfigured: true,
    minimumImpact: 'medium',
    expectedVersion: 6,
  });
  await screen.findByText('每日草稿计划已保存');
});

it.each([
  [' alice，bob; alice ', ['alice', 'bob']],
  ['  ', []],
] as const)(
  'saves only notification recipients %j with both CAS versions while analysis is off',
  async (value, ids) => {
    policy.version = 7;
    replyWithPolicy({ notificationRecipients: [...ids], notificationVersion: 5 });
    render(<ManagementAutomation context={context} />);
    await screen.findByRole('textbox', { name: '通知人' });
    setRecipients('bad/id');
    expect(noticeSave()).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('通知人工号格式不正确');
    setRecipients(Array.from({ length: 21 }, (_, i) => `user-${i}`).join(','));
    expect(noticeSave()).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('通知人不能超过 20 人');
    expect(write).not.toHaveBeenCalled();
    setRecipients(value);
    fireEvent.click(noticeSave());
    expectWrite('PUT', 'auto-analysis', {
      ...initialBody,
      expectedVersion: 7,
      notificationRecipients: ids,
      expectedNotificationVersion: 4,
    });
    await waitFor(() => expect(recipients()).toHaveValue(ids.join(', ')));
    expect(analysis()).toHaveAttribute('aria-checked', 'false');
    expect(write).toHaveBeenCalledTimes(1);
    expect(readPolicy).toHaveBeenCalledTimes(2);
  },
);

it('reconciles a version conflict without replaying or overwriting the rejected plan draft', async () => {
  policy.enabled = true;
  const recheck = deferred();
  readPolicy.mockImplementationOnce(async () => policy).mockReturnValueOnce(recheck.promise);
  write.mockRejectedValueOnce({ status: 409, message: 'upstream-only-detail' });
  render(<ManagementAutomation context={context} />);
  await screen.findByRole('switch', { name: '自动分析' });
  setTime('10:30');
  setRecipients('unrelated-draft');
  fireEvent.click(planSave());
  expectWrite('PUT', 'auto-analysis', {
    ...initialBody,
    enabled: true,
    dailyConfigured: true,
    dailyTime: '10:30',
    minimumImpact: 'medium',
  });
  expect(await screen.findByRole('alert')).toHaveTextContent('配置已变化');
  expect(screen.queryByText('upstream-only-detail')).not.toBeInTheDocument();
  expect(analysis()).toBeDisabled();
  expect(planSave()).toBeDisabled();
  policy = { ...policy, dailyConfigured: true, dailyTime: '12:00', version: 8, source: 'database' };
  await act(async () => recheck.resolve(policy));
  expect(time()).toHaveValue('10:30');
  expect(screen.getByText('12:00')).toBeInTheDocument();
  expect(planSave()).toBeDisabled();
  expect(recipients()).toHaveValue('unrelated-draft');
  expect(write).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '使用当前计划' }));
  expect(time()).toHaveValue('12:00');
  replyWithPolicy({ dailyTime: '12:30', version: 9 });
  setTime('12:30');
  fireEvent.click(planSave());
  expectWrite('PUT', 'auto-analysis', {
    ...initialBody,
    enabled: true,
    dailyConfigured: true,
    dailyTime: '12:30',
    minimumImpact: 'medium',
    expectedVersion: 8,
  });
  await screen.findByText('每日草稿计划已保存');
  expect(write).toHaveBeenCalledTimes(2);
});

it('requires reviewing changed recipients even when only the independent notification CAS version moved', async () => {
  write.mockImplementationOnce(async () => {
    policy = { ...policy, notificationVersion: 5, notificationRecipients: ['current-owner'] };
    throw { status: 409 };
  });
  render(<ManagementAutomation context={context} />);
  await screen.findByRole('textbox', { name: '通知人' });
  setRecipients('my-draft');
  fireEvent.click(noticeSave());
  await screen.findByText('current-owner');
  expect(recipients()).toHaveValue('my-draft');
  expect(noticeSave()).toBeDisabled();
  expect(write).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: '使用当前通知人' }));
  expect(recipients()).toHaveValue('current-owner');
  replyWithPolicy({ notificationVersion: 6, notificationRecipients: ['reviewed-user'] });
  setRecipients('reviewed-user');
  fireEvent.click(noticeSave());
  expectWrite('PUT', 'auto-analysis', {
    ...initialBody,
    notificationRecipients: ['reviewed-user'],
    expectedNotificationVersion: 5,
  });
  await screen.findByText('通知人已保存');
});

it('serializes writes through receipt validation and keeps an unchanged draft on an unknown outcome', async () => {
  const receipt = deferred();
  const recheck = deferred();
  write.mockReturnValueOnce(receipt.promise);
  readPolicy.mockImplementationOnce(async () => policy).mockReturnValueOnce(recheck.promise);
  render(<ManagementAutomation context={context} />);
  await screen.findByRole('textbox', { name: '通知人' });
  setRecipients('my-draft');
  fireEvent.click(noticeSave());
  expect(screen.getByText('正在保存设置…')).toHaveAttribute('role', 'status');
  expect(analysis()).toBeDisabled();
  expect(noticeSave()).toBeDisabled();
  fireEvent.click(noticeSave());
  expect(write).toHaveBeenCalledTimes(1);
  await act(async () => receipt.resolve({ workflowId: 'another-workflow', enabled: false, version: 0 }));
  expect(screen.getByRole('alert')).toHaveTextContent('未能确认操作结果');
  expect(screen.queryByText('通知人已保存')).not.toBeInTheDocument();
  expect(noticeSave()).toBeDisabled();
  await act(async () => recheck.resolve(policy));
  expect(recipients()).toHaveValue('my-draft');
  expect(noticeSave()).toBeEnabled();
  expect(readPolicy).toHaveBeenCalledTimes(2);
  expect(write).toHaveBeenCalledTimes(1);
});

const job = (kind: string, id: string, status = 'blocked') => ({ id, kind, status, attempts: 2, reason: null });

it.each([
  ['auto_run', '查看自动分析记录', '自动分析记录', '重试分析', 'analysis', 'all', 20],
  ['auto_draft', '查看自动优化记录', '自动优化记录', '重试生成', 'optimization', 'all', 20],
  ['auto_notice', '查看通知异常', '通知发送异常', '重发通知', 'notification', 'attention', 8],
] as const)(
  'submits only the selected %s ID and refetches the active history and eligibility on receipt',
  async (kind, openHistory, region, action, recordKind, status, limit) => {
    const chosen = job(kind, 'chosen');
    const other = job(kind, 'another-eligible');
    const ineligible = job(kind, 'unconfirmed');
    const pending = deferred();
    const requeued = { ...initialStatus, jobs: [job(kind, 'chosen', 'pending')], retryableJobs: [other] };
    readStatus
      .mockResolvedValueOnce({ ...initialStatus, jobs: [chosen], retryableJobs: [other, chosen] })
      .mockResolvedValueOnce(requeued);
    readRecords
      .mockResolvedValueOnce({ jobs: [chosen, ineligible, job(kind, 'unknown', 'uncertain')], nextCursor: null })
      .mockResolvedValueOnce({ jobs: requeued.jobs, nextCursor: null });
    write.mockReturnValueOnce(pending.promise);
    render(<ManagementAutomation context={context} />);
    fireEvent.click(await screen.findByRole('button', { name: openHistory }));
    const history = within(screen.getByRole('region', { name: region }));
    const retry = await history.findByRole('button', { name: action });
    fireEvent.click(screen.getByText('近期任务与可重试任务详情'));
    expect(screen.getAllByRole('button', { name: action })).toEqual([retry]);
    expect(write).not.toHaveBeenCalled();
    fireEvent.click(retry);
    expectWrite('POST', 'automation-retry', { jobId: 'chosen' });
    expect(retry).toBeDisabled();
    expect(analysis()).toBeDisabled();
    expect(screen.getByText('正在提交本条重试…')).toHaveAttribute('role', 'status');
    fireEvent.click(retry);
    await act(async () => pending.resolve(requeued));
    expect(await screen.findByText(/本条任务已加入重试队列/)).toHaveAttribute('role', 'status');
    expect(screen.queryByRole('button', { name: action })).not.toBeInTheDocument();
    expect(readStatus).toHaveBeenCalledTimes(2);
    expect(readRecords.mock.calls).toEqual(
      Array.from({ length: 2 }, () => [{ user_id: 'editor', kind: recordKind, period: 'all', status, limit }]),
    );
    expect(write).toHaveBeenCalledTimes(1);
  },
);

it('offers no detached retry when filters hide the eligible record and refreshes after the server rejects a stale target', async () => {
  const chosen = job('auto_run', 'chosen');
  const waiting = job('auto_run', 'chosen', 'waiting');
  readStatus
    .mockResolvedValueOnce({ ...initialStatus, jobs: [chosen], retryableJobs: [chosen] })
    .mockResolvedValue({ ...initialStatus, jobs: [waiting] });
  readRecords.mockImplementation(async (query) => ({
    jobs: (query as { status: string }).status === 'done' ? [] : [chosen],
    nextCursor: null,
  }));
  write.mockImplementationOnce(async () => {
    readRecords.mockResolvedValue({ jobs: [waiting], nextCursor: null });
    throw { status: 409 };
  });
  render(<ManagementAutomation context={context} />);
  fireEvent.click(await screen.findByRole('button', { name: '查看自动分析记录' }));
  await screen.findByRole('button', { name: '重试分析' });
  fireEvent.click(screen.getByText('近期任务与可重试任务详情'));
  await choose('执行记录状态', '已结束');
  await screen.findByText('没有符合筛选条件的记录');
  expect(screen.queryByRole('button', { name: '重试分析' })).not.toBeInTheDocument();
  await choose('执行记录状态', '全部状态');
  fireEvent.click(await screen.findByRole('button', { name: '重试分析' }));
  expectWrite('POST', 'automation-retry', { jobId: 'chosen' });
  expect(await screen.findByRole('alert')).toHaveTextContent('该任务当前不可重试');
  await within(screen.getByRole('region', { name: '自动分析记录' })).findByText('等待结果');
  expect(screen.queryByText(/本条任务已加入重试队列/)).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试分析' })).not.toBeInTheDocument();
  expect(await screen.findByText('暂无可重试任务')).toBeInTheDocument();
  expect(readStatus).toHaveBeenCalledTimes(2);
  expect(readRecords).toHaveBeenCalledTimes(4);
  expect(write).toHaveBeenCalledTimes(1);
});

it('requires a matching blocked status entry and withholds retries when the status refresh fails', async () => {
  const chosen = job('auto_run', 'chosen');
  const waiting = job('auto_run', 'waiting', 'waiting');
  const mismatched = job('auto_run', 'mismatched');
  const invalid = job('auto_run', 'x'.repeat(129));
  readStatus
    .mockResolvedValueOnce({
      ...initialStatus,
      retryableJobs: [chosen, { ...waiting, status: 'blocked' }, { ...mismatched, kind: 'auto_draft' }, invalid],
    })
    .mockRejectedValueOnce({ status: 503 });
  readRecords.mockResolvedValue({ jobs: [chosen, waiting, mismatched, invalid], nextCursor: null });
  render(<ManagementAutomation context={context} />);
  fireEvent.click(await screen.findByRole('button', { name: '查看自动分析记录' }));
  const records = within(screen.getByRole('region', { name: '自动分析记录' }));
  expect(await records.findAllByRole('button', { name: '重试分析' })).toHaveLength(1);
  fireEvent.click(records.getByRole('button', { name: '刷新记录' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('服务暂不可用');
  expect(await records.findByText('等待结果')).toBeInTheDocument();
  expect(records.queryByRole('button', { name: '重试分析' })).not.toBeInTheDocument();
  expect(readStatus).toHaveBeenCalledTimes(2);
  expect(readRecords).toHaveBeenCalledTimes(2);
  expect(write).not.toHaveBeenCalled();
});

it('aborts a pending write when identity changes and ignores its late receipt', async () => {
  const pending = deferred();
  write.mockReturnValueOnce(pending.promise);
  const { rerender } = render(<ManagementAutomation context={context} />);
  await screen.findByRole('switch', { name: '自动分析' });
  fireEvent.click(analysis());
  const signal = request.mock.calls.find(([, options]) => options?.method === 'PUT')?.[1]?.signal;
  expect(signal?.aborted).toBe(false);
  rerender(<ManagementAutomation context={{ ...context, userId: 'another-editor' }} />);
  expect(signal?.aborted).toBe(true);
  await screen.findByRole('switch', { name: '自动分析' });
  await act(async () => pending.resolve({ ...policy, enabled: true, version: 1 }));
  expect(analysis()).toHaveAttribute('aria-checked', 'false');
  expect(screen.queryByText('自动分析已开启')).not.toBeInTheDocument();
  expect(readPolicy).toHaveBeenCalledTimes(2);
  expect(write).toHaveBeenCalledTimes(1);
});
