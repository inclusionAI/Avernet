/** @jest-environment jsdom */
// Load Jest before the Umi-dependent module graph.
import { beforeEach, expect, it, jest } from '@jest/globals';

import EvolutionFactory from '@/pages/EvolutionFactory';
import RecoveryWorkspace from '@/pages/EvolutionFactory/Recovery';
import { RecoveryDetail } from '@/pages/EvolutionFactory/Recovery/RecoveryDetail';
import type { RecoveryListItem, RecoveryTask } from '@/domain/recovery/types';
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
    getSessionRecoveryConversationOrigin: (env: string) => ({
      status: 'available', value: env === 'prod' ? 'https://production.example' : 'https://pre.example',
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
  recoveryApi: { list: jest.fn(), detail: jest.fn(), bots: jest.fn() },
}));

function context(spaceId?: string) {
  return { spaceId, key: `owner:${spaceId || ''}`, ready: Boolean(spaceId), loading: !spaceId, error: '' } as ReturnType<typeof useEvolutionContext>;
}
beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(useLocation).mockReturnValue({ pathname: '/evolution-factory', search: '?tab=recovery', hash: '' } as ReturnType<typeof useLocation>);
  jest.mocked(useEvolutionContext).mockReturnValue(context('42'));
  jest.mocked(recoveryApi.list).mockResolvedValue({ items: [], page: 1, pageSize: 20, total: 0 });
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
  expect(recoveryApi.list).not.toHaveBeenCalled();
  expect(recoveryApi.bots).not.toHaveBeenCalled();
  fireEvent.click(tab);
  expect(history.push).toHaveBeenCalledWith('/evolution-factory?tab=recovery');
});

it('loads the list at the recovery entry and defers bot settings reads until opened', async () => {
  const mock = jest.mocked(recoveryApi);
  mock.list.mockResolvedValue({ items: [], page: 1, pageSize: 20, total: 0 });
  render(
    <>
      <EvolutionModeSwitch tab="recovery" />
      <RecoveryWorkspace spaceId={42} loading={false} ready />
    </>,
  );
  expect(await screen.findByText('暂无自愈任务')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '自愈设置' })).toBeInTheDocument();
  expect(mock.list).toHaveBeenCalledWith(expect.objectContaining({ spaceId: '42' }), undefined);
  expect(recoveryApi.bots).not.toHaveBeenCalled();
});

it('preserves the initial detail link but clears old-space filters and detail before the next request', async () => {
  const mock = jest.mocked(recoveryApi);
  mock.detail.mockImplementation(() => new Promise(() => {}));
  const search = '?tab=recovery&recoveryBot=old-bot&recoveryEnv=prod&recoveryBotName=Old&recoveryPage=7'
    + '&recoveryTaskId=SR-original&recoveryStatus=failed&recoveryPageSize=50&keep=1';
  jest.mocked(useLocation).mockReturnValue({ pathname: '/evolution-factory', search, hash: '#anchor' } as ReturnType<typeof useLocation>);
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
  expect(history.replace).toHaveBeenCalledWith('/evolution-factory?tab=recovery&recoveryStatus=failed&recoveryPageSize=50&keep=1#anchor');
  expect(mock.detail).not.toHaveBeenCalled();
  expect(mock.list).not.toHaveBeenCalled();
  jest.mocked(useLocation).mockReturnValue({ pathname: '/evolution-factory',
    search: '?tab=recovery&recoveryStatus=failed&recoveryPageSize=50&keep=1', hash: '#anchor' } as ReturnType<typeof useLocation>);
  view.rerender(<EvolutionFactory />);
  expect(await screen.findByText('没有符合条件的任务')).toBeInTheDocument();
  expect(mock.list).toHaveBeenCalledWith(expect.objectContaining({ spaceId: '97', page: 1, pageSize: 50,
    botId: undefined, env: undefined, status: 'failed' }), undefined);
});

it('reloads an unfiltered list for the new space and ignores an old-space response arriving later', async () => {
  const mock = jest.mocked(recoveryApi);
  let resolveOld!: (page: Awaited<ReturnType<typeof recoveryApi.list>>) => void;
  mock.list.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }));
  const view = render(<EvolutionFactory />);
  expect(mock.list).toHaveBeenCalledWith(expect.objectContaining({ spaceId: '42' }), undefined);
  jest.mocked(useEvolutionContext).mockReturnValue(context('97'));
  view.rerender(<EvolutionFactory />);
  expect(await screen.findByText('暂无自愈任务')).toBeInTheDocument();
  await act(async () => { resolveOld({ items: [], page: 1, pageSize: 20, total: 210 }); });
  expect(mock.list).toHaveBeenLastCalledWith(expect.objectContaining({ spaceId: '97', page: 1 }), undefined);
  expect(history.replace).not.toHaveBeenCalled();
  expect(screen.queryByText(/210/)).not.toBeInTheDocument();
});

it('keeps the three Bot evolution tabs together and underlined in TeamClaw', () => {
  render(<><EvolutionModeSwitch tab="templates" /><EvolutionTabs tab="templates" /></>);
  expect(screen.getByRole('button', { name: 'Bot进化' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('tablist', { name: 'Bot进化入口' })).toHaveClass('border-b');
  expect(screen.getByRole('tab', { name: '评测模板' })).toHaveClass('border-primary');
  expect(screen.getAllByRole('tab')).toHaveLength(3);
});


const namedRecovery: RecoveryListItem = {
  taskId: 'SR-directory-name', botName: 'Directory Bot', botId: 'full-bot-identifier-2026', entityId: 'owner',
  env: 'prod', sessionKey: 'agent:main:session:original:user:owner', status: 'completed', phase: 'verify',
  effect: 'recovered', createdAt: 1,
};

it.each(['prod', 'pre'])('shows the directory name and full Bot ID and opens the %s conversation host', async (env) => {
  jest.mocked(recoveryApi.list).mockResolvedValue({ items: [{ ...namedRecovery, env }], page: 1, pageSize: 20, total: 1 });
  render(<RecoveryWorkspace spaceId="42" ready loading={false} />);
  const table = await screen.findByRole('table', { name: '自愈任务列表' });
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
    taskId: namedRecovery.taskId, botName: namedRecovery.botName, status: 'completed', phase: 'verify', canOperate: false,
    request: { target: { bot_id: namedRecovery.botId, entity_id: 'owner', env: 'prod', engine: 'OC' },
      session_key: namedRecovery.sessionKey, event_id: 'diagnosis', diagnosis: 'Recorded diagnostic' },
    plan: null, judgment: null, timeline: [],
  };
  jest.mocked(recoveryApi.detail).mockResolvedValue(task);
  render(<RecoveryDetail taskId={task.taskId} onBack={() => {}} />);
  await screen.findAllByText(namedRecovery.botName!);
  const label = screen.getByText('Bot 名称');
  expect(label.parentElement).toHaveTextContent(namedRecovery.botName!);
  expect(screen.getByText('Bot ID').parentElement).toHaveTextContent(namedRecovery.botId);
  expect(screen.getByRole('link', { name: '查看原会话' })).toHaveAttribute('href',
    expect.stringContaining('https://production.example/workspace/chat?'));
});

it.each([
  ['completed', 'no_recovery_needed', 'unknown', '无需自愈'],
  ['completed', undefined, 'unknown', '尚未确认'],
  ['canceled', undefined, 'unknown', '尚未确认'],
  ['completed', 'no_recovery_needed', 'recovered', '已恢复'],
  ['completed', 'no_recovery_needed', 'not_recovered', '未恢复'],
] as const)('shows %s / %s / %s as %s in the list', async (status, completionReason, effect, expected) => {
  jest.mocked(recoveryApi.list).mockResolvedValue({
    items: [
      {
        taskId: 'result-display',
        botId: 'test-bot',
        entityId: 'test-owner',
        env: 'prod',
        sessionKey: 'agent:main:test',
        status,
        phase: 'assess',
        effect,
        completionReason,
        createdAt: 1,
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
  jest.mocked(useLocation).mockReturnValue({ pathname: '/evolution-factory',
    search: '?openMonitoringSettings=1&keep=1', hash: '' } as ReturnType<typeof useLocation>);
  jest.mocked(useEvolutionContext).mockReturnValue(context());
  jest.mocked(recoveryApi.bots).mockResolvedValue({ items: [], nextCursor: null });
  const view = render(<EvolutionFactory />);
  expect(recoveryApi.bots).not.toHaveBeenCalled();
  jest.mocked(useEvolutionContext).mockReturnValue(context('42'));
  view.rerender(<EvolutionFactory />);
  expect(await screen.findByRole('dialog')).toHaveTextContent('自愈设置');
  expect(recoveryApi.bots).toHaveBeenCalledWith(expect.objectContaining({ spaceId: '42' }), expect.any(AbortSignal));
  fireEvent.click(screen.getByRole('button', { name: '关闭自愈设置' }));
  expect(history.push).toHaveBeenLastCalledWith('/evolution-factory?keep=1&tab=recovery');
  jest.mocked(useLocation).mockReturnValue({ pathname: '/evolution-factory',
    search: '?tab=recovery&keep=1', hash: '' } as ReturnType<typeof useLocation>);
  view.rerender(<EvolutionFactory />);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});
