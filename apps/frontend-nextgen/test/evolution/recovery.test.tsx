/** @jest-environment jsdom */
// Load Jest before the Umi-dependent module graph.
import { beforeEach, expect, it, jest } from '@jest/globals';

import type { RecoveryRecordDetail } from '@/domain/recovery/records';
import type { RecoveryListItem, RecoveryTask } from '@/domain/recovery/types';
import EvolutionFactory from '@/pages/EvolutionFactory';
import RecoveryWorkspace from '@/pages/EvolutionFactory/Recovery';
import { RecoveryDetail } from '@/pages/EvolutionFactory/Recovery/RecoveryDetail';
import { EvolutionModeSwitch, EvolutionTabs } from '@/pages/EvolutionFactory/shared';
import { useEvolutionContext } from '@/pages/EvolutionFactory/useEvolutionContext';
import { recoveryApi } from '@/services/backendApi/clawinsight/recoveryController';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { history, useLocation } from '@umijs/max';

jest.mock('@/capabilities', () => ({
  ...jest.requireActual<typeof import('@/capabilities')>('@/capabilities'),
  getCapabilities: () => ({
    ...jest.requireActual<typeof import('@/capabilities')>('@/capabilities').getCapabilities(),
    getSessionRecoveryEnabled: () => ({ value: true }),
    getSessionRecoverySettingsGuide: () => ({
      status: 'available',
      value: { practiceUrl: 'https://guide.example/practice#recovery', serviceContacts: '平台同学' },
    }),
    getSessionRecoveryConversationOrigin: (env: string) => ({
      status: 'available',
      value: env === 'prod' ? 'https://production.example' : 'https://pre.example',
    }),
  }),
}));
jest.mock('@umijs/max', () => ({
  history: { push: jest.fn(), replace: jest.fn() },
  useLocation: jest.fn(() => ({ pathname: '/evolution-factory', search: '?tab=recovery', hash: '' })),
}));
jest.mock('@/pages/EvolutionFactory/useEvolutionContext', () => ({ useEvolutionContext: jest.fn() }));
jest.mock('@/pages/EvolutionFactory/DomainList', () => ({ __esModule: true, default: () => null }));
jest.mock('@/pages/EvolutionFactory/TaskList', () => ({ __esModule: true, default: () => null }));
jest.mock('@/pages/EvolutionFactory/VersionList', () => ({ __esModule: true, default: () => null }));
jest.mock('@/pages/EvolutionFactory/TaskTypePicker', () => ({ TaskTypePicker: () => null }));
jest.mock('@/services/backendApi/clawinsight/recoveryController', () => ({
  recoveryApi: { records: jest.fn(), record: jest.fn(), list: jest.fn(), detail: jest.fn(), bots: jest.fn(), confirmOwner: jest.fn(), decide: jest.fn() },
}));

function context(spaceId?: string) {
  return {
    spaceId,
    key: `owner:${spaceId || ''}`,
    ready: Boolean(spaceId),
    loading: !spaceId,
    error: '',
  } as ReturnType<typeof useEvolutionContext>;
}
beforeEach(() => {
  jest.clearAllMocks();
  jest
    .mocked(useLocation)
    .mockReturnValue({ pathname: '/evolution-factory', search: '?tab=recovery', hash: '' } as ReturnType<
      typeof useLocation
    >);
  jest.mocked(useEvolutionContext).mockReturnValue(context('42'));
  jest.mocked(recoveryApi.records).mockResolvedValue({ items: [], page: 1, pageSize: 20, total: 0, conclusions: [] });
});

it('opens recovery under intelligent evolution and does not load settings or task data before space readiness', () => {
  render(
    <>
      <EvolutionModeSwitch tab="recovery" />
      <EvolutionTabs tab="recovery" />
      <RecoveryWorkspace loading={false} ready={false} />
    </>,
  );
  const tab = screen.getByRole('button', { name: 'Bot自愈' });
  expect(tab).toHaveAttribute('aria-pressed', 'true');
  expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
  expect(screen.getByRole('region', { name: 'Bot自愈' })).toHaveTextContent('请先选择可访问的空间');
  expect(screen.queryByRole('button', { name: '自愈设置' })).not.toBeInTheDocument();
  expect(recoveryApi.records).not.toHaveBeenCalled();
  expect(recoveryApi.bots).not.toHaveBeenCalled();
  fireEvent.click(tab);
  expect(history.push).toHaveBeenCalledWith('/evolution-factory?tab=recovery');
});

it('loads the list at the recovery entry and defers bot settings reads until opened', async () => {
  const mock = jest.mocked(recoveryApi);
  mock.records.mockResolvedValue({ items: [], page: 1, pageSize: 20, total: 0, conclusions: [] });
  render(
    <>
      <EvolutionModeSwitch tab="recovery" />
      <RecoveryWorkspace spaceId={42} loading={false} ready />
    </>,
  );
  expect(await screen.findByText('暂无诊断自愈记录')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '自愈设置' })).toBeInTheDocument();
  expect(mock.records).toHaveBeenCalledWith(expect.objectContaining({ spaceId: '42' }), undefined);
  expect(recoveryApi.bots).not.toHaveBeenCalled();
});

it('preserves the initial detail link but clears old-space filters and detail before the next request', async () => {
  const mock = jest.mocked(recoveryApi);
  mock.detail.mockImplementation(() => new Promise(() => {}));
  const search =
    '?tab=recovery&recoveryBot=old-bot&recoveryEnv=prod&recoveryBotName=Old&recoveryPage=7' +
    '&recoveryTaskId=SR-original&recoveryStatus=failed&recoveryPageSize=50&keep=1';
  jest
    .mocked(useLocation)
    .mockReturnValue({ pathname: '/evolution-factory', search, hash: '#anchor' } as ReturnType<typeof useLocation>);
  jest.mocked(useEvolutionContext).mockReturnValue(context());
  const view = render(<EvolutionFactory />);
  expect(mock.detail).not.toHaveBeenCalled();
  jest.mocked(useEvolutionContext).mockReturnValue(context('42'));
  view.rerender(<EvolutionFactory />);
  expect(mock.detail).toHaveBeenCalledWith('SR-original', { includeDiagnosis: 'true' }, expect.any(AbortSignal));
  expect(history.replace).not.toHaveBeenCalled();
  mock.detail.mockClear();
  jest.mocked(useEvolutionContext).mockReturnValue(context());
  view.rerender(<EvolutionFactory />);
  jest.mocked(useEvolutionContext).mockReturnValue(context('97'));
  view.rerender(<EvolutionFactory />);
  expect(history.replace).toHaveBeenCalledWith(
    '/evolution-factory?tab=recovery&recoveryStatus=failed&recoveryPageSize=50&keep=1#anchor',
  );
  expect(mock.detail).not.toHaveBeenCalled();
  expect(mock.records).not.toHaveBeenCalled();
  jest.mocked(useLocation).mockReturnValue({
    pathname: '/evolution-factory',
    search: '?tab=recovery&recoveryStatus=failed&recoveryPageSize=50&keep=1',
    hash: '#anchor',
  } as ReturnType<typeof useLocation>);
  view.rerender(<EvolutionFactory />);
  expect(await screen.findByText('没有符合条件的记录')).toBeInTheDocument();
  expect(mock.records).toHaveBeenCalledWith(
    expect.objectContaining({
      spaceId: '97',
      page: 1,
      pageSize: 50,
      botId: undefined,
      env: undefined,
      status: 'failed',
    }),
    undefined,
  );
});

it('reloads an unfiltered list for the new space and ignores an old-space response arriving later', async () => {
  const mock = jest.mocked(recoveryApi);
  let resolveOld!: (page: Awaited<ReturnType<typeof recoveryApi.records>>) => void;
  mock.records.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveOld = resolve;
      }),
  );
  const view = render(<EvolutionFactory />);
  expect(mock.records).toHaveBeenCalledWith(expect.objectContaining({ spaceId: '42' }), undefined);
  jest.mocked(useEvolutionContext).mockReturnValue(context('97'));
  view.rerender(<EvolutionFactory />);
  expect(await screen.findByText('暂无诊断自愈记录')).toBeInTheDocument();
  await act(async () => {
    resolveOld({ items: [], page: 1, pageSize: 20, total: 210, conclusions: [] });
  });
  expect(mock.records).toHaveBeenLastCalledWith(expect.objectContaining({ spaceId: '97', page: 1 }), undefined);
  expect(history.replace).not.toHaveBeenCalled();
  expect(screen.queryByText(/210/)).not.toBeInTheDocument();
});

it('keeps the three Bot evolution tabs together and underlined in TeamClaw', () => {
  render(
    <>
      <EvolutionModeSwitch tab="templates" />
      <EvolutionTabs tab="templates" />
    </>,
  );
  expect(screen.getByRole('button', { name: 'Bot进化' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('tablist', { name: 'Bot进化入口' })).toHaveClass('border-b');
  expect(screen.getByRole('tab', { name: '评测模板' })).toHaveClass('border-primary');
  expect(screen.getAllByRole('tab')).toHaveLength(3);
});

const namedRecovery: RecoveryListItem = {
  taskId: 'SR-directory-name',
  botName: 'Directory Bot',
  botId: 'full-bot-identifier-2026',
  entityId: 'owner',
  env: 'prod',
  sessionKey: 'agent:main:session:original:user:owner',
  status: 'completed',
  phase: 'verify',
  effect: 'recovered',
  createdAt: 1,
};

const namedRecord = {
  ...namedRecovery,
  recordId: 'task:SR-directory-name',
  diagnosisId: 'diagnosis',
  conclusion: '外部服务异常',
  diagnosedAtMs: null,
  createdAtMs: 1,
  completionReason: null,
  overview: '',
};

it.each(['prod', 'pre'])('shows the directory name and full Bot ID and opens the %s conversation host', async (env) => {
  jest.mocked(recoveryApi.records).mockResolvedValue({
    items: [
      {
        ...namedRecord,
        env,
        recordId: 'task:SR-directory-name',
        diagnosisId: 'diagnosis',
        conclusion: '外部服务异常',
        diagnosedAtMs: null,
        createdAtMs: 1,
        completionReason: null,
        overview: '',
      },
    ],
    page: 1,
    pageSize: 20,
    total: 1,
    conclusions: [],
  });
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const table = await screen.findByRole('table', { name: '诊断自愈记录列表' });
  expect(within(table).getByText(namedRecovery.botName!)).toBeInTheDocument();
  expect(within(table).getByText(namedRecovery.botId)).toBeInTheDocument();
  const link = within(table).getByRole('link', { name: '查看原会话' });
  const url = new URL(link.getAttribute('href')!);
  expect(url.origin).toBe(env === 'prod' ? 'https://production.example' : 'https://pre.example');
  expect(url.searchParams.get('bot')).toBe(`${namedRecovery.botId}:owner`);
  expect(url.searchParams.get('session')).toBe(namedRecovery.sessionKey);
});

it('shows the real Bot name in task information and preserves the production conversation host in details', async () => {
  const task: RecoveryTask = {
    taskId: namedRecovery.taskId,
    botName: namedRecovery.botName,
    status: 'completed',
    phase: 'verify',
    canOperate: false,
    request: {
      target: { bot_id: namedRecovery.botId, entity_id: 'owner', env: 'prod', engine: 'OC' },
      session_key: namedRecovery.sessionKey,
      event_id: 'diagnosis',
      diagnosis: 'Recorded diagnostic',
    },
    plan: null,
    judgment: null,
    timeline: [],
  };
  jest.mocked(recoveryApi.detail).mockResolvedValue(task);
  render(<RecoveryDetail taskId={task.taskId} onBack={() => {}} />);
  await screen.findAllByText(namedRecovery.botName!);
  const label = screen.getByText('Bot 名称');
  expect(label.parentElement).toHaveTextContent(namedRecovery.botName!);
  expect(screen.getByText('Bot ID').parentElement).toHaveTextContent(namedRecovery.botId);
  expect(screen.getByText('会话 Key').parentElement).toHaveTextContent(namedRecovery.sessionKey);
  expect(screen.getByText('Owner ID').parentElement).toHaveTextContent('owner');
  expect(screen.getByRole('heading', { name: '诊断与自愈详情' }).closest('header')).not.toHaveTextContent(
    namedRecovery.botId,
  );
  expect(screen.queryByText('任务编号')).not.toBeInTheDocument();
  expect(screen.queryByText('诊断编号')).not.toBeInTheDocument();
  expect(screen.getByText('创建时间')).toBeInTheDocument();
  expect(screen.getByText('最近更新')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: '查看原会话' })).toHaveAttribute(
    'href',
    expect.stringContaining('https://production.example/workspace/chat?'),
  );
});

it.each([
  ['completed', 'no_recovery_needed', 'unknown', '无需自愈'],
  ['completed', undefined, 'unknown', '尚未确认'],
  ['canceled', undefined, 'unknown', '尚未确认'],
  ['completed', 'no_recovery_needed', 'recovered', '已恢复'],
  ['completed', 'no_recovery_needed', 'not_recovered', '未恢复'],
] as const)('shows %s / %s / %s as %s in the list', async (status, completionReason, effect, expected) => {
  jest.mocked(recoveryApi.records).mockResolvedValue({
    items: [
      {
        recordId: 'task:result-display',
        diagnosisId: 'result-diagnosis',
        conclusion: '外部服务异常',
        diagnosedAtMs: 1,
        overview: '',
        taskId: 'result-display',
        botId: 'test-bot',
        entityId: 'test-owner',
        env: 'prod',
        sessionKey: 'agent:main:test',
        status,
        phase: 'assess',
        effect,
        completionReason: completionReason ?? null,
        createdAtMs: 1,
      },
    ],
    page: 1,
    pageSize: 20,
    total: 1,
  });
  render(<RecoveryWorkspace spaceId={42} loading={false} ready />);
  const badges = await screen.findAllByText(expected);
  expect(badges.every((badge) => badge.classList.contains('bg-muted'))).toBe(expected === '无需自愈');
  expect(screen.queryAllByText('尚未确认')).toHaveLength(expected === '尚未确认' ? badges.length : 0);
});

it('opens settings from a direct link only after space readiness and preserves URL state on close', async () => {
  jest.mocked(useLocation).mockReturnValue({
    pathname: '/evolution-factory',
    search: '?openMonitoringSettings=1&keep=1',
    hash: '',
  } as ReturnType<typeof useLocation>);
  jest.mocked(useEvolutionContext).mockReturnValue(context());
  jest.mocked(recoveryApi.bots).mockResolvedValue({ items: [], nextCursor: null });
  const view = render(<EvolutionFactory />);
  expect(recoveryApi.bots).not.toHaveBeenCalled();
  jest.mocked(useEvolutionContext).mockReturnValue(context('42'));
  view.rerender(<EvolutionFactory />);
  const settings = await screen.findByRole('dialog', { name: '自愈设置' });
  const practice = within(settings).getByRole('link', { name: '查看诊断自愈实践案例' });
  expect(practice).toHaveAttribute('href', 'https://guide.example/practice#recovery');
  expect(practice).toHaveAttribute('target', '_blank');
  expect(settings).toHaveTextContent('跨空间展示的 Bot 仅供查看');
  expect(settings).toHaveTextContent('服务 Bot 需评估后由平台开启，请联系平台同学。');
  expect(recoveryApi.bots).toHaveBeenCalledWith(expect.objectContaining({ spaceId: '42' }), expect.any(AbortSignal));
  fireEvent.click(screen.getByRole('button', { name: '关闭自愈设置' }));
  expect(history.push).toHaveBeenLastCalledWith('/evolution-factory?keep=1&tab=recovery');
  jest
    .mocked(useLocation)
    .mockReturnValue({ pathname: '/evolution-factory', search: '?tab=recovery&keep=1', hash: '' } as ReturnType<
      typeof useLocation
    >);
  view.rerender(<EvolutionFactory />);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(await screen.findByText('暂无诊断自愈记录')).toBeInTheDocument();
});

it('shows normal and abnormal diagnosis-only records without recovery controls and opens their diagnosis detail', async () => {
  jest.mocked(recoveryApi.records).mockResolvedValue({
    page: 1,
    pageSize: 20,
    total: 2,
    conclusions: ['正常', '外部服务异常'],
    items: [
      {
        recordId: 'diagnosis:normal',
        diagnosisId: 'normal',
        taskId: null,
        botId: 'bot',
        entityId: 'owner',
        env: 'prod',
        sessionKey: 'session',
        conclusion: '正常',
        diagnosedAtMs: 1000,
        createdAtMs: null,
        status: 'not_needed',
        phase: null,
        effect: null,
        completionReason: null,
        overview: '正常业务',
      },
      {
        recordId: 'diagnosis:alert',
        diagnosisId: 'alert',
        taskId: null,
        botId: 'bot',
        entityId: 'owner',
        env: 'prod',
        sessionKey: 'session',
        conclusion: '外部服务异常',
        diagnosedAtMs: 2000,
        createdAtMs: null,
        status: 'not_created',
        phase: null,
        effect: null,
        completionReason: null,
        overview: '诊断内容',
      },
    ],
  });
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const table = await screen.findByRole('table', { name: '诊断自愈记录列表' });
  expect(within(table).getByText('正常')).toBeInTheDocument();
  expect(within(table).getByText('无需自愈')).toBeInTheDocument();
  expect(within(table).getAllByText('不适用')).toHaveLength(2);
  expect(screen.queryByRole('textbox', { name: /关键词/ })).not.toBeInTheDocument();
  fireEvent.click(within(table).getByText('诊断内容'));
  expect(history.push).toHaveBeenCalledWith('/evolution-factory?tab=recovery&recoveryRecordId=diagnosis%3Aalert');
});

it('sends conclusion, effect, status and diagnosis dates to the server before pagination', async () => {
  jest.mocked(useLocation).mockReturnValue({
    pathname: '/evolution-factory',
    search:
      '?tab=recovery&recoveryStatus=not_created&recoveryConclusion=正常&recoveryEffect=unknown&recoveryStart=2026-12-01&recoveryEnd=2026-12-02&recoveryPage=2',
    hash: '',
  } as ReturnType<typeof useLocation>);
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  expect(recoveryApi.records).toHaveBeenCalledWith(
    expect.objectContaining({
      status: 'not_created',
      conclusion: '正常',
      effect: 'unknown',
      start: String(Date.parse('2026-12-01T00:00:00+08:00')),
      end: String(Date.parse('2026-12-03T00:00:00+08:00')),
      page: 2,
    }),
    undefined,
  );
  expect(await screen.findByText('没有符合条件的记录')).toBeInTheDocument();
});

it('uses the shared diagnosis detail without recovery progress and keeps refresh and back actions', async () => {
  const record: RecoveryRecordDetail = {
    ...namedRecord,
    recordId: 'diagnosis:only',
    taskId: null,
    status: 'not_needed',
    conclusion: '正常',
    businessDiagnosis: '用户要求取消查询，原任务正常结束。',
    systemDiagnosis: '未发现系统异常。',
  };
  jest.mocked(recoveryApi.record).mockResolvedValue(record);
  const onBack = jest.fn();
  render(<RecoveryDetail recordId={record.recordId} spaceId="42" onBack={onBack} />);
  expect(await screen.findByText(record.businessDiagnosis!)).toBeInTheDocument();
  expect(screen.getByText('会话 Key').parentElement).toHaveTextContent(namedRecovery.sessionKey);
  expect(screen.getByRole('heading', { name: '任务信息' })).toBeInTheDocument();
  expect(screen.getByText('Owner ID').parentElement).toHaveTextContent(record.entityId);
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
  expect(recoveryApi.detail).not.toHaveBeenCalled();
  const diagnosis = screen.getByRole('heading', { name: '诊断详情' }).parentElement!;
  expect(diagnosis).toHaveTextContent('诊断结论');
  expect(diagnosis).toHaveTextContent('诊断时间');
  expect(screen.queryByText('诊断编号')).not.toBeInTheDocument();
  expect(screen.queryByText('任务编号')).not.toBeInTheDocument();
  expect(screen.queryByText('核验结果')).not.toBeInTheDocument();
  expect(screen.queryByText('恢复结果')).not.toBeInTheDocument();
  expect(screen.queryByText('修复方案详情')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /停止/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '刷新' }));
  await act(async () => {});
  expect(recoveryApi.record).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole('button', { name: '返回记录列表' }));
  expect(onBack).toHaveBeenCalledTimes(1);
});

it('uses Chinese conclusion labels while preserving the original server filter value', async () => {
  const conclusion = '知识缺失 / workflow_incomplete';
  jest.mocked(useLocation).mockReturnValue({
    pathname: '/evolution-factory',
    search: `?tab=recovery&recoveryConclusion=${encodeURIComponent(conclusion)}`,
    hash: '',
  } as ReturnType<typeof useLocation>);
  jest.mocked(recoveryApi.records).mockResolvedValue({
    items: [{ ...namedRecord, conclusion }],
    page: 1,
    pageSize: 20,
    total: 1,
    conclusions: [conclusion],
  });
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const table = await screen.findByRole('table', { name: '诊断自愈记录列表' });
  expect(within(table).getByText('知识缺失 · 工作流程不完整')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '筛选' }));
  expect(screen.getByRole('combobox', { name: '诊断结论' })).toHaveTextContent('知识缺失 · 工作流程不完整');
  expect(screen.queryByText(/workflow_incomplete/)).not.toBeInTheDocument();
  expect(
    screen
      .getAllByRole('combobox')
      .map((element) => element.getAttribute('aria-label'))
      .filter((label) => ['诊断结论', '自愈状态', '恢复结果'].includes(label || '')),
  ).toEqual(['诊断结论', '自愈状态', '恢复结果']);
  expect(recoveryApi.records).toHaveBeenCalledWith(expect.objectContaining({ conclusion }), undefined);
});

it('opens the real recovery task when a diagnosis record already has one', async () => {
  const task: RecoveryTask = {
    taskId: namedRecovery.taskId,
    botName: namedRecovery.botName,
    status: 'completed',
    phase: 'verify',
    canOperate: false,
    request: {
      target: { bot_id: namedRecovery.botId, entity_id: namedRecovery.entityId, env: 'prod', engine: 'TE' },
      session_key: namedRecovery.sessionKey,
      event_id: 'diag-linked',
      diagnosis: '真实诊断',
    },
    plan: null,
    judgment: null,
    timeline: [],
  };
  jest.mocked(recoveryApi.record).mockResolvedValue({
    ...namedRecord,
    diagnosisId: 'diag-linked',
    businessDiagnosis: '原始诊断',
    systemDiagnosis: null,
  });
  jest.mocked(recoveryApi.detail).mockResolvedValue(task);
  render(<RecoveryDetail recordId={namedRecord.recordId} spaceId="42" onBack={() => {}} />);
  expect(await screen.findByText('真实诊断')).toBeInTheDocument();
  expect(recoveryApi.detail).toHaveBeenCalledWith(task.taskId, { includeDiagnosis: 'true' }, expect.any(AbortSignal));
  expect(screen.queryByText('任务编号')).not.toBeInTheDocument();
  expect(screen.queryByText('诊断编号')).not.toBeInTheDocument();
});

it('keeps unknown diagnosis subtypes distinguishable instead of dropping them', async () => {
  const conclusion = '异常中断 / new_timeout';
  jest.mocked(recoveryApi.records).mockResolvedValue({
    items: [{ ...namedRecord, conclusion }],
    page: 1,
    pageSize: 20,
    total: 1,
    conclusions: [conclusion],
  });
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const table = await screen.findByRole('table', { name: '诊断自愈记录列表' });
  expect(within(table).getByText('异常中断 · new_timeout')).toBeInTheDocument();
});

it('keeps detailed filters collapsed and preserves applied conditions when closing them', async () => {
  jest
    .mocked(useLocation)
    .mockReturnValue({
      pathname: '/evolution-factory',
      search: '?tab=recovery&recoveryConclusion=正常',
      hash: '',
    } as ReturnType<typeof useLocation>);
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  await screen.findByText('没有符合条件的记录');
  const toggle = screen.getByRole('button', { name: '筛选' });
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect(toggle).toHaveClass('text-primary');
  expect(screen.queryByRole('combobox', { name: '诊断结论' })).not.toBeInTheDocument();
  fireEvent.click(toggle);
  expect(screen.getByRole('region', { name: '详细筛选' })).toBeVisible();
  expect(screen.getByRole('combobox', { name: '诊断结论' })).toHaveTextContent('正常');
  fireEvent.click(toggle);
  expect(screen.queryByRole('region', { name: '详细筛选' })).not.toBeInTheDocument();
  expect(history.push).not.toHaveBeenCalled();
  expect(recoveryApi.records).toHaveBeenLastCalledWith(expect.objectContaining({ conclusion: '正常' }), undefined);
});

it('switches record categories through server filters and resets pagination while retaining Bot and dates', async () => {
  const location = (search: string) =>
    jest
      .mocked(useLocation)
      .mockReturnValue({ pathname: '/evolution-factory', search, hash: '' } as ReturnType<typeof useLocation>);
  location(
    '?tab=recovery&recoveryBot=bot&recoveryEnv=prod&recoveryPage=3&recoveryConclusion=正常&recoveryStatus=failed&recoveryEffect=unknown&recoveryStart=2026-12-01',
  );
  const view = render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  await screen.findByRole('tab', { name: '自愈成功' });
  for (const [label, succeeded, needsOwner] of [
    ['自愈成功', '1', null],
    ['需要你处理', null, '1'],
    ['全部', null, null],
  ] as const) {
    fireEvent.click(screen.getByRole('tab', { name: label }));
    const url = String(jest.mocked(history.push).mock.calls.at(-1)![0]);
    const params = new URLSearchParams(url.split('?')[1]);
    expect(params.get('recoveryStatus')).toBeNull();
    expect(params.get('recoveryNeedsOwner')).toBe(needsOwner);
    expect(params.get('recoverySucceeded')).toBe(succeeded);
    expect(params.get('recoveryEffect')).toBeNull();
    expect(params.get('recoveryConclusion')).toBeNull();
    expect(params.get('recoveryPage')).toBeNull();
    expect(params.get('recoveryBot')).toBe('bot');
    expect(params.get('recoveryEnv')).toBe('prod');
    expect(params.get('recoveryStart')).toBe('2026-12-01');
    location('?' + params);
    view.rerender(<RecoveryWorkspace spaceId="42" ready loading={false} />);
    await act(async () => {});
    expect(screen.getByRole('tab', { name: label })).toHaveAttribute('aria-selected', 'true');
    expect(recoveryApi.records).toHaveBeenLastCalledWith(
      expect.objectContaining({ status: undefined, needsOwner: needsOwner ? true : undefined,
        succeeded: succeeded ? true : undefined, effect: undefined, botId: 'bot', page: 1 }),
      undefined,
    );
  }
});

it('allows keyboard navigation between record categories', async () => {
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const all = screen.getByRole('tab', { name: '全部' });
  all.focus();
  fireEvent.keyDown(all, { key: 'ArrowRight' });
  expect(screen.getByRole('tab', { name: '自愈成功' })).toHaveFocus();
  expect(String(jest.mocked(history.push).mock.calls.at(-1)![0])).toContain('recoverySucceeded=1');
  fireEvent.keyDown(screen.getByRole('tab', { name: '自愈成功' }), { key: 'End' });
  expect(screen.getByRole('tab', { name: '需要你处理' })).toHaveFocus();
  expect(String(jest.mocked(history.push).mock.calls.at(-1)![0])).toContain('recoveryNeedsOwner=1');
  await act(async () => {});
});

it('keeps the raw recovered filter separate from the successful recovery category', async () => {
  jest.mocked(useLocation).mockReturnValue({ pathname: '/evolution-factory',
    search: '?tab=recovery&recoveryEffect=recovered', hash: '' } as ReturnType<typeof useLocation>);
  jest.mocked(recoveryApi.records).mockResolvedValue({ items: [{ ...namedRecord,
    completionReason: 'user_continued', effect: 'recovered', overview: '用户续聊，自愈让路' }],
    total: 1, page: 1, pageSize: 20, conclusions: [] });
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const table = await screen.findByRole('table', { name: '诊断自愈记录列表' });
  expect(screen.getByRole('tab', { name: '全部' })).toHaveAttribute('aria-selected', 'true');
  expect(recoveryApi.records).toHaveBeenLastCalledWith(expect.objectContaining({ effect: 'recovered', succeeded: undefined }), undefined);
  expect(within(table).getByText('已让路')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: '自愈成功' }));
  const params = new URLSearchParams(String(jest.mocked(history.push).mock.calls.at(-1)![0]).split('?')[1]);
  expect(params.get('recoverySucceeded')).toBe('1');
  expect(params.get('recoveryEffect')).toBeNull();
});

it('keeps terminal Owner handoffs completed in the needs-owner category and preserves the real detail link', async () => {
  jest.mocked(useLocation).mockReturnValue({ pathname: '/evolution-factory',
    search: '?tab=recovery&recoveryNeedsOwner=1', hash: '' } as ReturnType<typeof useLocation>);
  jest.mocked(recoveryApi.records).mockResolvedValue({ items: [{ ...namedRecord,
    completionReason: 'owner_handoff', effect: 'unknown', overview: '需要 Owner 接手处理' }],
    total: 1, page: 1, pageSize: 20, conclusions: [] });
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const table = await screen.findByRole('table', { name: '诊断自愈记录列表' });
  expect(screen.getByRole('tab', { name: '需要你处理' })).toHaveAttribute('aria-selected', 'true');
  expect(recoveryApi.records).toHaveBeenLastCalledWith(expect.objectContaining({ needsOwner: true, status: undefined }), undefined);
  expect(within(table).getByText('已转交 Owner')).toBeInTheDocument();
  expect(within(table).queryByText('等待用户处理')).not.toBeInTheDocument();
  fireEvent.click(within(table).getByText('需要 Owner 接手处理'));
  expect(String(jest.mocked(history.push).mock.calls.at(-1)![0])).toContain('recoveryTaskId=SR-directory-name');
});

it.each(['owner_handoff', 'mcp_permission_required'] as const)(
  'shows the complete Owner instructions and terminal history for %s without approval controls', async (completionReason) => {
    const summary = '## 原任务目标\n\n读取指定文档。\n\n## 剩余阻塞\n\n文档检索后端不可用。\n\n## 具体 Owner 事项\n\n联系服务提供方确认检索服务状态。';
    const task: RecoveryTask = {
      taskId: 'handoff', status: 'completed', phase: 'plan', completionReason, canOperate: true,
      request: { target: { bot_id: 'bot', entity_id: 'owner', env: 'prod', engine: 'OC' },
        event_id: 'diagnosis', session_key: 'session', diagnosis: '读取文档时受阻。' },
      plan: null, judgment: { effect: 'not_recovered', summary },
      final_summary: '文档检索服务仍不可用，请联系服务方；服务恢复后继续原任务。',
      timeline: [
        { event_id: 'message', at_ms: 2, actor: 'service', kind: 'message', summary: '发送续接指引',
          payload: { result: { status: 'accepted', message: '请继续原任务。', delivery_key: 'guidance' } } },
        { event_id: 'handoff', at_ms: 3, actor: 'agent', kind: 'termination', summary,
          payload: { completion_reason: completionReason } },
      ],
    };
    jest.mocked(recoveryApi.detail).mockResolvedValue(task);
    render(<RecoveryDetail taskId={task.taskId} onBack={() => {}} />);
    await screen.findByRole('heading', { name: 'Owner 处理指引' });
    const ownerSection = screen.getByRole('region', { name: '转交说明' });
    expect(within(ownerSection).getByText('文档检索服务仍不可用，请联系服务方；服务恢复后继续原任务。')).toBeVisible();
    expect(screen.getByText('联系服务提供方确认检索服务状态。')).not.toBeVisible();
    const instruction = screen.getByRole('heading', { name: 'Owner 处理指引' });
    expect(screen.getByRole('heading', { name: '处理经过' }).compareDocumentPosition(instruction) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(instruction.compareDocumentPosition(screen.getByRole('heading', { name: '恢复结果' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole('region', { name: '转交说明' })).toBeVisible();
    expect(within(ownerSection).queryByRole('list')).not.toBeInTheDocument();
    expect(within(ownerSection).getByText('查看详细内容')).toBeVisible();
    expect(screen.getAllByText('文档检索后端不可用。', { selector: 'p' }).every((node) => node.closest('details') !== null)).toBe(true);
    expect(screen.getByText('读取指定文档。')).not.toBeVisible();
    fireEvent.click(screen.getByText('查看详细内容'));
    expect(screen.getByText('读取指定文档。')).toBeVisible();
    expect(screen.getAllByText('已转交 Owner').length).toBeGreaterThan(0);
    expect(screen.getByText('本次自愈已结束，剩余事项需你接手处理。')).toBeVisible();
    expect(screen.getByText('未恢复')).toBeVisible();
    expect(screen.getAllByText('向 Bot 发送恢复指引').length).toBeGreaterThan(0);
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    expect(screen.queryByText('未核验')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /停止任务|确认完整方案|拒绝方案|我已处理/ })).not.toBeInTheDocument();
  },
);

it('keeps recovered historical handoffs as optional suggestions rather than blocking Owner work', async () => {
  jest.mocked(recoveryApi.detail).mockResolvedValue({
    taskId: 'recovered-handoff', status: 'completed', phase: 'verify', completionReason: 'owner_handoff',
    canOperate: false, request: { target: { bot_id: 'bot', entity_id: 'owner', env: 'prod', engine: 'OC' },
      event_id: 'diagnosis', session_key: 'session', diagnosis: '原任务受阻。' },
    plan: null, judgment: { effect: 'recovered', summary: '详细建议：补充调用方式和使用说明。' },
    final_summary: '原任务已完成；建议补充使用说明。', timeline: [],
  });
  render(<RecoveryDetail taskId="recovered-handoff" onBack={() => {}} />);
  await screen.findByRole('heading', { name: 'Owner 优化建议' });
  expect(screen.getByText('原任务已恢复，后续建议可按需处理，本次自愈已结束。')).toBeVisible();
  expect(screen.getAllByText('原任务已完成；建议补充使用说明。').some((node) => node.closest('details') === null)).toBe(true);
  expect(screen.queryByText('本次自愈已结束，剩余事项需你接手处理。')).not.toBeInTheDocument();
  expect(screen.getByText('已恢复')).toBeVisible();
});

it.each(['## 具体 Owner 事项\n\n详细处理步骤。', '没有标题的详细处理记录。'])(
  'keeps a missing historical short summary explicit and the full report expandable: %s', async (summary) => {
    jest.mocked(recoveryApi.detail).mockResolvedValue({
      taskId: 'legacy-handoff', status: 'completed', phase: 'assess', completionReason: 'owner_handoff',
      canOperate: false, request: { target: { bot_id: 'bot', entity_id: 'owner', env: 'prod', engine: 'OC' },
        event_id: 'diagnosis', session_key: 'session', diagnosis: '原任务受阻。' },
      plan: null, judgment: { effect: 'not_recovered', summary }, timeline: [],
    });
    render(<RecoveryDetail taskId="legacy-handoff" onBack={() => {}} />);
    await screen.findByRole('heading', { name: 'Owner 处理指引' });
    expect(screen.getByText('简短说明暂不可用，可展开查看详细内容。')).toBeVisible();
    const report = screen.getByText('查看详细内容').closest('details')!;
    expect(report).not.toHaveAttribute('open');
    fireEvent.click(within(report).getByText('查看详细内容'));
    expect(report).toHaveAttribute('open');
    expect(within(report).getByText(summary.includes('具体 Owner 事项') ? '详细处理步骤。' : summary)).toBeVisible();
  },
);

it('preserves all paragraphs of a result report without recognized result headings', async () => {
  jest.mocked(recoveryApi.detail).mockResolvedValue({
    taskId: 'complete-report', status: 'completed', phase: 'verify', canOperate: false,
    request: { target: { bot_id: 'bot', entity_id: 'owner', env: 'prod', engine: 'OC' },
      event_id: 'diagnosis', session_key: 'session', diagnosis: '原任务受阻。' },
    plan: null, judgment: { effect: 'unknown', summary: '## 处理记录\n\n已发送指引。\n\n## 后续情况\n\n仍需要核对原任务结果。' },
    final_summary: '已核查现场并发送指引，结果尚未确认。', timeline: [],
  });
  render(<RecoveryDetail taskId="complete-report" onBack={() => {}} />);
  expect(await screen.findByText('仍需要核对原任务结果。')).toBeVisible();
  expect(screen.getByText('已核查现场并发送指引，结果尚未确认。')).toBeVisible();
  const header = screen.getByRole('heading', { name: '诊断与自愈详情' }).closest('header');
  expect(header).toHaveTextContent('已结束');
  expect(header).not.toHaveTextContent('已完成');
});


it('preserves the existing pending Owner card and confirmation flow after diagnosis', async () => {
  const task: RecoveryTask = {
    taskId: 'pending-card', status: 'waiting_owner', phase: 'assess', canOperate: true,
    request: { target: { bot_id: 'bot', entity_id: 'owner', env: 'prod', engine: 'OC' },
      event_id: 'diagnosis', session_key: 'session', diagnosis: 'MCP 尚未激活。' },
    ownerRequest: { requestId: 'owner-request', status: 'pending', createdAtMs: 1,
      summary: '查询文档需要启用对应能力。', instructions: '请在能力集中激活文档查询 MCP。' },
    plan: null, judgment: null, timeline: [],
  };
  jest.mocked(recoveryApi.detail).mockResolvedValue(task);
  jest.mocked(recoveryApi.confirmOwner).mockResolvedValue({ ok: true });
  render(<RecoveryDetail taskId={task.taskId} onBack={() => {}} />);
  const action = await screen.findByRole('heading', { name: '需要你处理' });
  expect(screen.getByRole('heading', { name: '诊断详情' }).compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByText('请在能力集中激活文档查询 MCP。')).toBeVisible();
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '已处理，继续核验' })); });
  expect(recoveryApi.confirmOwner).toHaveBeenCalledWith('pending-card', 'owner-request', '');
  expect(screen.queryByRole('heading', { name: 'Owner 处理指引' })).not.toBeInTheDocument();
});

it('preserves the optimized plan layout and the complete-plan approval flow', async () => {
  const task: RecoveryTask = {
    taskId: 'pending-plan', status: 'waiting_owner', phase: 'plan', canOperate: true,
    request: { target: { bot_id: 'bot', entity_id: 'owner', env: 'prod', engine: 'OC' },
      event_id: 'diagnosis', session_key: 'session', diagnosis: '需要按方案恢复查询能力。' },
    plan: { digest: 'plan-digest', approvedAt: null, summary: '检查配置后执行恢复。', basis: '配置缺失。',
      scope: '仅调整目标 Bot 的查询配置。', verification: '原会话能读取文档。',
      owner_cooperation: [{ request: '确认可操作的 Bot 范围。', basis: '限制修复影响。' }],
      actions: [{ actionId: 'restore', summary: '恢复查询配置并验证。', risk: '查询短暂不可用。', verification: '验证查询响应。' }] },
    judgment: null, timeline: [],
  };
  jest.mocked(recoveryApi.detail).mockResolvedValue(task);
  jest.mocked(recoveryApi.decide).mockResolvedValue({ ok: true });
  render(<RecoveryDetail taskId={task.taskId} onBack={() => {}} />);
  const heading = await screen.findByRole('heading', { name: '修复方案详情' });
  expect(screen.getByRole('heading', { name: '诊断详情' }).compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(screen.getByRole('heading', { name: '操作安排' })).toBeVisible();
  expect(screen.getByRole('heading', { name: '修复范围' })).toBeVisible();
  const approve = screen.getByRole('button', { name: '确认完整方案' });
  expect(approve).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: '上述配合条件已满足，可以按此方案执行' }));
  expect(approve).toBeEnabled();
  await act(async () => { fireEvent.click(approve); });
  expect(recoveryApi.decide).toHaveBeenCalledWith('pending-plan', {
    plan_digest: 'plan-digest', approved: true, cooperation_done: true, feedback: '',
  });
});
