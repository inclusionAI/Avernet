/** @jest-environment jsdom */
import { DebugChatPanel, notifyAssistantTurnSettled } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { useBotSessionFilesFeature } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import { botSessionService } from '@/services/workspace/botSessionService';
import '@testing-library/jest-dom';
import { render, waitFor } from '@testing-library/react';

jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotSessionFilesFeature');
jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn(), listModels: jest.fn(), createSession: jest.fn(), deleteSession: jest.fn() },
}));
jest.mock('@/components/BotWorkshop/Editor/DebugChatComposer', () => ({
  DebugChatComposer: () => <div data-testid="composer" />,
}));
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({
  useBotModels: () => ({ models: [], activeModelId: null, isLoadingModels: false, selectModel: jest.fn() }),
}));

const bot = {
  id: 'default', name: 'Default Bot', ownerId: '197262',
  lifecycle: 'running', serviceMode: 'service', runtime: { engine: 'teclaw' },
} as BotDomain;

// 可变的 isRequesting：rerender 时 useBotChat 返回新对象，驱动面板内的终态 effect。
let requesting = false;

beforeEach(() => {
  jest.clearAllMocks();
  requesting = false;
  jest.mocked(useBotSessionFilesFeature).mockImplementation(
    () =>
      ({
        filesSupported: false,
        fileDrawerOpen: false,
        openFileDrawer: jest.fn(),
        closeFileDrawer: jest.fn(),
        cancelUploads: jest.fn(),
        featureNode: null,
      }) as unknown as ReturnType<typeof useBotSessionFilesFeature>,
  );
  jest.mocked(botSessionService.listSessions).mockResolvedValue({ ok: true, data: [] });
  jest.mocked(botSessionService.listModels).mockResolvedValue({ ok: true, data: [] });
  jest.mocked(useBotChat).mockImplementation(
    () =>
      ({
        chat: { messages: [], isRequesting: requesting },
        connectionStatus: 'disconnected',
        send: jest.fn(),
        stop: jest.fn(),
      }) as unknown as ReturnType<typeof useBotChat>,
  );
});

describe('notifyAssistantTurnSettled（一轮回复结束的纯判定）', () => {
  test('isRequesting 真转假即通知', () => {
    expect(notifyAssistantTurnSettled(true, false)).toBe(true);
  });

  test('空闲持续、请求持续与请求开始都不通知', () => {
    expect(notifyAssistantTurnSettled(false, false)).toBe(false);
    expect(notifyAssistantTurnSettled(true, true)).toBe(false);
    expect(notifyAssistantTurnSettled(false, true)).toBe(false);
  });
});

test('调试对话一轮结束（isRequesting 真转假）触发一次 onAssistantTurnSettled', async () => {
  const onAssistantTurnSettled = jest.fn();
  const view = render(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      runtimeStage="draft"
      onAssistantTurnSettled={onAssistantTurnSettled}
    />,
  );
  await waitFor(() => expect(botSessionService.listSessions).toHaveBeenCalled());
  expect(onAssistantTurnSettled).not.toHaveBeenCalled();

  // 请求开始：不触发
  requesting = true;
  view.rerender(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      runtimeStage="draft"
      onAssistantTurnSettled={onAssistantTurnSettled}
    />,
  );
  expect(onAssistantTurnSettled).not.toHaveBeenCalled();

  // 一轮结束：触发一次
  requesting = false;
  view.rerender(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      runtimeStage="draft"
      onAssistantTurnSettled={onAssistantTurnSettled}
    />,
  );
  expect(onAssistantTurnSettled).toHaveBeenCalledTimes(1);

  // 空闲持续：不再重复触发
  view.rerender(
    <DebugChatPanel
      bot={bot}
      authenticatedUserId="197262"
      runtimeStage="draft"
      onAssistantTurnSettled={onAssistantTurnSettled}
    />,
  );
  expect(onAssistantTurnSettled).toHaveBeenCalledTimes(1);
});
