/** @jest-environment jsdom */
import { ServicePublicationDrawer } from '@/components/BotWorkshop/ServicePublicationDrawer';
import { useServicePublications } from '@/hooks/useServicePublications';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

jest.mock('@/hooks/useServicePublications', () => ({ useServicePublications: jest.fn() }));

const mockedPublications = useServicePublications as jest.MockedFunction<typeof useServicePublications>;

beforeEach(() => {
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class ResizeObserverMock {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
});

test('在发布与阶段推进中展示并确认升级服务 Bot 版本', async () => {
  const upgrade = jest.fn().mockResolvedValue(undefined);
  mockedPublications.mockReturnValue({
    items: [
      {
        publicationId: 17,
        cardId: 'service:bot-1:17',
        version: 2,
        status: 'running',
        internalStatus: 'success',
        availableActions: ['upgrade'],
        createdAt: '2026-08-26T10:00:00Z',
        updatedAt: '2026-08-26T10:00:00Z',
      },
    ],
    loading: false,
    reload: jest.fn(),
    advance: jest.fn(),
    restart: jest.fn(),
    cancel: jest.fn(),
    offline: jest.fn(),
    retry: jest.fn(),
    resetToDraft: jest.fn(),
    upgrade,
    deleteDraft: jest.fn(),
  });
  const bot = mapBotDto({
    bot_id: 'bot-1',
    bot_name: 'Service Bot',
    bot_type: 'service',
    kind: 'service',
    engine: 'openclaw',
    display_state: 'service_online',
    owner_entity_id: 'owner-1',
  }).item;

  render(<ServicePublicationDrawer bot={bot} onClose={jest.fn()} />);
  expect(mockedPublications).toHaveBeenCalledWith('bot-1', 'owner-1');
  fireEvent.click(screen.getByRole('button', { name: '升级' }));
  fireEvent.click(screen.getByRole('button', { name: '确认升级' }));

  expect(upgrade).toHaveBeenCalledWith(17);
});

test('发布与阶段推进不混入重启发布和删除', () => {
  mockedPublications.mockReturnValue({
    items: [
      {
        publicationId: 18,
        cardId: 'bot-2:18',
        version: 1,
        status: 'running',
        internalStatus: 'success',
        availableActions: ['publish_online', 'restart_publish', 'delete'],
        createdAt: '',
        updatedAt: '',
      },
    ],
    loading: false,
    reload: jest.fn(),
    advance: jest.fn(),
    restart: jest.fn(),
    cancel: jest.fn(),
    offline: jest.fn(),
    retry: jest.fn(),
    resetToDraft: jest.fn(),
    upgrade: jest.fn(),
    deleteDraft: jest.fn(),
  });
  const bot = mapBotDto({ bot_id: 'bot-2', bot_name: 'Service Bot', engine: 'openclaw', bot_type: 'service' }).item;
  render(<ServicePublicationDrawer bot={bot} onClose={jest.fn()} />);
  expect(screen.getByRole('button', { name: '提交正式运行' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重启发布' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '删除草稿' })).not.toBeInTheDocument();
});

/** 失败详情承载面（add-servicebot-failed-reset-draft）：诊断块结论先行 + 日志式原因。 */
test('失败版本展示诊断块与日志式失败原因，徽章标部署失败', () => {
  mockedPublications.mockReturnValue({
    items: [
      {
        publicationId: 19,
        cardId: 'service:bot-3:19',
        version: 2,
        status: 'deploying',
        internalStatus: 'failed',
        // 最新失败记录：后端版本最新性守卫下发 reset_to_draft
        // （OpenSpec add-reset-draft-newer-version-guard）。
        availableActions: ['retry', 'reset_to_draft'],
        deployment: {
          action: 'publish',
          target: 'online',
          status: 'failed',
          errorMessage: 'health check timeout',
          startedAt: '2026-12-03T06:21:00Z',
          finishedAt: '2026-12-03T06:22:05Z',
        },
        createdAt: '',
        updatedAt: '2026-12-03T06:22:05Z',
      },
    ],
    loading: false,
    reload: jest.fn(),
    advance: jest.fn(),
    restart: jest.fn(),
    cancel: jest.fn(),
    offline: jest.fn(),
    retry: jest.fn(),
    resetToDraft: jest.fn(),
    upgrade: jest.fn(),
    deleteDraft: jest.fn(),
  });
  const bot = mapBotDto({ bot_id: 'bot-3', bot_name: 'Service Bot', engine: 'openclaw', bot_type: 'service' }).item;
  render(<ServicePublicationDrawer bot={bot} onClose={jest.fn()} />);
  // 徽章与诊断块各有一处「部署失败」。
  expect(screen.getAllByText('部署失败').length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText('health check timeout')).toBeInTheDocument();
  expect(screen.getByText(/目标阶段/)).toBeInTheDocument();
  expect(screen.getByText(/开始时间/)).toBeInTheDocument();
  expect(screen.queryByText('failed')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '退回草稿' })).toBeInTheDocument();
});

/** 版本最新性守卫（OpenSpec add-reset-draft-newer-version-guard）：
 *  旧失败版本卡由后端守卫收回 reset_to_draft 动作，抽屉不再对 internalStatus
 *  自渲染「退回草稿」——历史失败行只保留重试与诊断信息。 */
test('守卫未下发 reset_to_draft 的旧失败版本不渲染退回草稿按钮', () => {
  mockedPublications.mockReturnValue({
    items: [
      {
        publicationId: 18,
        cardId: 'service:bot-3:18',
        version: 1,
        status: 'deploying',
        internalStatus: 'failed',
        availableActions: ['retry'],
        createdAt: '',
        updatedAt: '2026-12-03T06:22:05Z',
      },
    ],
    loading: false,
    reload: jest.fn(),
    advance: jest.fn(),
    restart: jest.fn(),
    cancel: jest.fn(),
    offline: jest.fn(),
    retry: jest.fn(),
    resetToDraft: jest.fn(),
    upgrade: jest.fn(),
    deleteDraft: jest.fn(),
  });
  const bot = mapBotDto({ bot_id: 'bot-3', bot_name: 'Service Bot', engine: 'openclaw', bot_type: 'service' }).item;
  render(<ServicePublicationDrawer bot={bot} onClose={jest.fn()} />);
  expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '退回草稿' })).not.toBeInTheDocument();
});
