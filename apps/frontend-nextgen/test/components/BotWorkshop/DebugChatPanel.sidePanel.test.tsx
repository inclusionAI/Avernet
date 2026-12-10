/** @jest-environment jsdom */
/**
 * 调试对话副屏宿主与桥接（openspec wire-debug-chat-side-panel）：
 * ① <AixUI type="panel"> 触发持久宿主 openTab（type:'umd'，_componentKey 完整点路径）；
 * ② aixBridge.submit 定向调试会话，task-ready execute 动作的 extra 在 build 层剥除；
 * ③ 卸载后 handler 注销（互斥回归——不劫持后续会话页）；
 * ④ present/dismiss 生命周期与 panelRef 连续性（会话切换 closePanelForce 由
 *   useBotChat.test.ts 的真实 effect 覆盖，此处验证 wiring 把 host handle 喂进 ref）。
 */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { storeBotCdnConfigs } from '@/services/bcs/libraryCdnInjector';
import { botSessionService } from '@/services/workspace/botSessionService';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import type { ChatMessage } from '@tc-chat/core';
import '@testing-library/jest-dom';
import { render, screen, waitFor } from '@testing-library/react';

const mockPanelOpenTab = jest.fn();
const mockClosePanelForce = jest.fn();
const mockPresent = jest.fn();
const mockDismiss = jest.fn();
const mockPanelHandle = {
  openTab: mockPanelOpenTab,
  closeTab: jest.fn(),
  updateTab: jest.fn(),
  focusTab: jest.fn(),
  openPanel: jest.fn(),
  closePanel: jest.fn(),
  closePanelForce: mockClosePanelForce,
  flushContext: jest.fn(() => ({ interactions: [], panelState: { tabs: [], activeTabId: null } })),
  flushInteractions: jest.fn(() => []),
};
const mockPanelHost = {
  handle: mockPanelHandle,
  activeOwnerId: null,
  isOpen: false,
  panelWidth: 0,
  panel: null,
  present: mockPresent,
  dismiss: mockDismiss,
  closePanel: jest.fn(),
  reportPanelWidth: jest.fn(),
};


jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({
  useBotModels: () => ({ models: [], activeModelId: null, isLoadingModels: false, selectModel: jest.fn() }),
}));
jest.mock('@/components/BotWorkshop/Editor/DebugChatInput', () => ({ DebugChatInput: () => null }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn() },
}));
// 持久副屏宿主以 fake owner 生命周期断言：handle 是注入消息树的 PanelContext 值本体。
// mock 前缀常量在模块级持有稳定引用（CLAUDE.md 钩子 mock 规约，防渲染环）。
jest.mock('@/components/Workspace/PersistentChatLayoutPanelHost', () => ({
  usePersistentChatLayoutPanelHost: () => mockPanelHost,
}));

const bot = { id: 'debug-bot', name: 'Debug Bot', ownerId: '842', lifecycle: 'running' } as BotDomain;
const humanId = '917';
const panelTag =
  '<AixUI component="rpp-prod.YofaAgentCanvas" type="panel" ' +
  'tab=\'{"id":"canvas-tab","title":"DataFlow 需求确认","closable":true,"defaultWidth":"65%"}\' ' +
  'params=\'{"workspaceId":"AGENT_CANVAS_20261104_60957","scenario":"AGENT_CANVAS"}\' />';
const message = (id: string, content: string): ChatMessage =>
  ({ id, role: 'assistant', content, blocks: [{ type: 'text', content }] }) as unknown as ChatMessage;
/** chatBridge.ts 经 installGlobal 写入 window 的全局桥（类型从 DOM Window 上取不到）。 */
const aixBridgeSubmit = (content: string, extra?: unknown): void => {
  const bridge = (window as unknown as { aixBridge?: { submit: (c: string, e?: unknown) => void } }).aixBridge;
  if (!bridge) throw new Error('window.aixBridge 未就绪（chatBridge 模块未加载）');
  bridge.submit(content, extra);
};

function chat(messages: ChatMessage[], onRequest: ReturnType<typeof jest.fn> = jest.fn()) {
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages, isRequesting: false, onRequest },
    historyReady: true,
    connectionStatus: 'connected',
  } as unknown as ReturnType<typeof useBotChat>);
  return onRequest;
}

beforeEach(() => {
  jest.clearAllMocks();
  useSpaceContextStore.getState().reset();
  jest.mocked(botSessionService.listSessions).mockResolvedValue({
    ok: true,
    data: [{ sessionId: 'session', botId: bot.id, title: 'History', messageCount: 2, gmtCreate: '', gmtModified: '' }],
  });
  // 数据面：把 rpp-prod → CDN 映射注入 window.aixLibraryCdnMap（等价于 render-screens 注册成功）。
  storeBotCdnConfigs(bot.id, bot.ownerId, [{ name: 'rpp-prod', cdn_url: 'https://cdn.example.test/yofa.umd.js' }]);
});

afterEach(() => jest.restoreAllMocks());

test('panel message opens a umd tab on the persistent host handle', async () => {
  chat([message('m1', panelTag)]);
  render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);

  await waitFor(() => expect(mockPanelOpenTab).toHaveBeenCalled());
  const tab = mockPanelOpenTab.mock.calls[0][0];
  expect(tab.id).toBe('canvas-tab');
  expect(tab.type).toBe('umd');
  expect(tab.title).toBe('DataFlow 需求确认');
  expect(tab.closable).toBe(true);
  expect(tab.params._componentKey).toBe('rpp-prod.YofaAgentCanvas');
  expect(tab.params._libraryName).toBe('rpp-prod');
  expect(tab.params.cdn).toBe('https://cdn.example.test/yofa.umd.js');
  // present 生命周期：mount 即以复合 owner 注册（design D2），defaultOpen=false 不弹面板。
  expect(mockPresent).toHaveBeenCalledWith('debug-chat:debug-bot:842', { defaultOpen: false }, false);
});

test('aixBridge.submit routes into the debug session and strips task_action extras', async () => {
  const onRequest = chat([message('m1', panelTag)]);
  render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
  await screen.findByText('DataFlow 需求确认', { exact: false });

  aixBridgeSubmit('hi');
  expect(onRequest).toHaveBeenCalledWith({
    content: 'hi',
    sessionId: 'session',
    userMessage: { content: 'hi', extra: { displayTime: expect.any(String) } },
  });

  // task-ready「确认」动作（__taskAction execute）：调试页无 taskExecuteHandler，
  // 拦截层透传 + build 层剥除 extra——只发普通消息内容（design D3）。
  aixBridgeSubmit('执行任务', { __taskAction: 'execute', task: { flowId: 'x' } });
  const lastCall = onRequest.mock.calls.at(-1)?.[0] ?? {};
  expect(lastCall.content).toBe('执行任务');
  expect(lastCall).not.toHaveProperty('__taskAction');
  expect(lastCall).not.toHaveProperty('task');
  expect(lastCall.sessionId).toBe('session');
});

test('unmount unregisters debug handlers so aixBridge no longer targets the debug session', async () => {
  const onRequest = chat([message('m1', 'plain text')]);
  const { unmount } = render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
  await screen.findByText('plain text');
  aixBridgeSubmit('before');
  expect(onRequest).toHaveBeenCalledTimes(1);

  // 卸载：dismiss owner（spec R3）+ unregisterHandler（spec R2 离开不再劫持）。
  unmount();
  expect(mockDismiss).toHaveBeenCalledWith('debug-chat:debug-bot:842', false);
  aixBridgeSubmit('late');
  expect(onRequest).toHaveBeenCalledTimes(1);
});

test('useBotChat receives a panelRef wired to the persistent host handle', async () => {
  chat([message('m1', 'plain text')]);
  render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} ownerId="842" />);
  await screen.findByText('plain text');

  // 会话切换 closePanelForce 的第一人称是 panelRef：验证喂给 useBotChat 的 ref
  // 就是持久宿主 handle（useBotChat.test.ts 已覆盖 session 变化即调 closePanelForce）。
  const ref = (useBotChat as unknown as jest.Mock).mock.calls[0]?.[2] as { current: unknown };
  expect(ref?.current).toBe(mockPanelHandle);
});
