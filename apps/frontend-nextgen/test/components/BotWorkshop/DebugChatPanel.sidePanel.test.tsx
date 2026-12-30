/**
 * @jest-environment jsdom
 *
 * 调试对话内嵌副屏组合回归（openspec debug-chat-embedded-side-panel spec R1–R3/R6 部分）：
 * 不 mock ChatLayout / ChatLayout.Panel / SidePanelContent——真实 SDK root 提供真实
 * PanelContext、containerWidth cloneElement 注入与真实 openTab 合并语义（上一版
 * wire-debug-chat-side-panel 的教训 D8：mock 宿主会把"0 宽不可见"这类宿主级缺陷盖住）。
 * 仅按既有 bridge.test 口径 mock useBotChat（消息由测试注入）与服务层。
 */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import { chatBridge } from '@/services/workspace/chatBridge';
import type { BotDomain } from '@/domain/botWorkshop';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { useBotSessionFileUpload } from '@/pages/Workspace/hooks/useBotSessionFileUpload';
import { botSessionService } from '@/services/workspace/botSessionService';
import { clearBotModelCache } from '@/services/workspace/botModelCache';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { registerPanelContent } from '@tc-chat/ui/es/SidePanelContent/registry';
import '@testing-library/jest-dom';
import { render, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';

jest.mock('@/pages/Workspace/hooks/useBotChat');
jest.mock('@/pages/Workspace/hooks/useBotSessionFileUpload');
jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn(), listModels: jest.fn(), createSession: jest.fn() },
}));
jest.mock('@/components/Workspace/TaskEscortPanel', () => ({
  TaskEscortPanel: () => null,
}));

/**
 * 桥座断言辅助：捕获 Composer 实收的 senderRef 并以替身 Sender 填充
 * （mock 前缀满足 jest.mock 工厂的提升白名单；替身在 render 期写入，
 * 早于 effects，故 useChatBridge 的 inputRef 同步可见）。
 */
const mockSenderRefBucket: {
  ref: { current: unknown } | null;
  insert: jest.Mock;
} = { ref: null, insert: jest.fn() };
jest.mock('@/components/BotWorkshop/Editor/DebugChatComposer', () => ({
  DebugChatComposer: (props: { senderRef?: { current: unknown } | null }) => {
    if (props.senderRef) {
      mockSenderRefBucket.ref = props.senderRef;
      props.senderRef.current = {
        focus: jest.fn(),
        blur: jest.fn(),
        clear: jest.fn(),
        getValue: () => '',
        insert: mockSenderRefBucket.insert,
        insertFileChips: jest.fn(),
        invalidateFileChips: jest.fn(),
      };
    }
    return <div data-testid="composer" />;
  },
}));
jest.mock('@/components/ui/Select', () => ({
  Select: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  SelectTrigger: () => null,
  SelectValue: () => null,
  SelectContent: () => null,
  SelectItem: () => null,
}));

const bot = {
  id: 'default', name: 'Default Bot', ownerId: '197262',
  lifecycle: 'running', serviceMode: 'non-service',
} as BotDomain;
const sessions = jest.mocked(botSessionService.listSessions);
const models = jest.mocked(botSessionService.listModels);
const chat = jest.mocked(useBotChat);

const PANEL_TAG =
  `<AixUI component="rpp-prod.YofaAgentCanvas" type="panel" `
  + `tab='{"id":"t-scrim","title":"排期画布","closable":true}' />`;

/** 测试替身 UMD 内容组件：注册进 SDK registry，凡 openTab/inline 合成 tab 都会挂载它。 */
function FakeUmdContent(props: { tab?: { id?: string; title?: string }; params?: Record<string, unknown> }) {
  return (
    <div
      data-testid="umd-instance"
      data-tab-id={props.tab?.id ?? ''}
      data-key={String(props.params?._componentKey ?? '')}
    >
      {props.tab?.title ?? ''}
    </div>
  );
}

interface ChatMessageInput {
  id: string;
  role: string;
  content: string;
}

/** 以注入消息构造 useBotChat mock 返回值（口径镜像 bridge.test 的 botChatRequest）。 */
function mockDebugChat(messages: ChatMessageInput[]) {
  return {
    chat: {
      messages,
      isRequesting: false,
      onRequest: jest.fn(),
      abort: jest.fn(),
    },
    connectionStatus: 'connected' as const,
    send: jest.fn(),
    stop: jest.fn(),
    historyReady: true,
  } as unknown as ReturnType<typeof useBotChat>;
}

/** 数据面：真实链路在此由 libraryCdnInjector 写 window，测试直接铺同一份全局映射。 */
function seedCdnMap() {
  const map = new Map([['rpp-prod', 'https://cdn.test/rpp-prod.js']]);
  (window as unknown as Record<string, unknown>).aixLibraryCdnMap = map;
  (window as unknown as Record<string, unknown>).aixGetLibraryCdn = (lib: string) => map.get(lib);
}

beforeAll(() => {
  // 本测试文件内的 'umd' 轨由替身接管（jest 按文件隔离模块注册表，不污染其他套件；
  // App 启动时的 registerSidePanelWiring 不在本文件 import,故 'umd' 原本未注册）。
  registerPanelContent('umd', FakeUmdContent);
});

beforeEach(() => {
  jest.mocked(useBotSessionFileUpload).mockReturnValue({ tasks: [], isUploading: false,
    stageFiles: jest.fn(), submit: jest.fn(), removeTask: jest.fn(), cancelAll: jest.fn(),
  });
  clearBotModelCache();
  jest.clearAllMocks();
  sessions.mockResolvedValue({ ok: true, data: [{
    sessionId: 's1', botId: 'default', title: 'Debug', messageCount: 0, gmtCreate: '', gmtModified: '',
  }] });
  models.mockResolvedValue({ ok: true, data: [] });
  seedCdnMap();
});

afterEach(() => {
  useWorkspaceStore.setState({ activeIdentityId: null });
  window.localStorage.removeItem('botworkshop:debug-panel-width');
  delete (window as unknown as Record<string, unknown>).aixLibraryCdnMap;
  delete (window as unknown as Record<string, unknown>).aixGetLibraryCdn;
});

it('assistant 消息贴 panel 标签 → 调试列内嵌副屏开 umd tab（title 上屏、_componentKey 透传、气泡内无内联镜像）', async () => {
  chat.mockReturnValue(mockDebugChat([{ id: 'm1', role: 'assistant', content: PANEL_TAG }]));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);

  // 真实 Panel 开屏:tab 挂载替身组件(= SidePanelContent 轨道已走通),标题上屏。
  await waitFor(() => expect(document.querySelector('[data-testid="umd-instance"]')).not.toBeNull());
  expect(document.body.textContent).toContain('排期画布');
  // 面板内容挂载替身组件且透传 _componentKey（spec R1 场景一参数面）。
  const instance = document.querySelector<HTMLElement>('[data-testid="umd-instance"]');
  expect(instance?.dataset.tabId).toBe('t-scrim');
  expect(instance?.dataset.key).toBe('rpp-prod.YofaAgentCanvas');
  // assistant 面板轴语义:气泡侧无内联镜像副本（SDK panel-component trigger 渲染 null）。
  expect(document.querySelectorAll('[data-testid="umd-instance"]').length).toBe(1);
});

it('同 tab.id 重复消息幂等合并不重复开', async () => {
  chat.mockReturnValue(mockDebugChat([
    { id: 'm1', role: 'assistant', content: PANEL_TAG },
    { id: 'm2', role: 'assistant', content: PANEL_TAG },
  ]));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);

  await waitFor(() => expect(document.querySelector('[data-testid="umd-instance"]')).not.toBeNull());
  // 只允许存在一个面板实例（同 id openTab 合并语义,spec R1 场景一末条）。
  await waitFor(() => expect(document.querySelectorAll('[data-testid="umd-instance"]').length).toBe(1));
});

it('用户消息贴 panel 标签 → 副屏开 tab + 气泡内源码摘要卡（对齐 /workspace/chat TextRenderer 形态,spec R2/R6）', async () => {
  chat.mockReturnValue(mockDebugChat([{ id: 'm1', role: 'user', content: PANEL_TAG }]));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);

  await waitFor(() => expect(document.querySelectorAll('[data-testid="umd-instance"]').length).toBe(1));
  const panelInstance = document.querySelector<HTMLElement>('[data-testid="umd-instance"]')!;
  // 组件本体唯一实例落 PanelArea:panel 轴标签被 SDK trigger 吞掉(开副屏、正文渲染 null)。
  expect(panelInstance.closest('.rounded-2xl')).toBeNull();
  expect(panelInstance.dataset.key).toBe('rpp-prod.YofaAgentCanvas');
  // workspace 同款:气泡内渲染 AixPanelPreviewCard 源码摘要卡——摘要行(role=button)
  // 携 tab 标题落在用户气泡容器内,而非渲染组件本体或残留原始标签文本。
  const summaries = Array.from(document.querySelectorAll<HTMLElement>('[role="button"]'))
    .filter((el) => el.textContent?.includes('排期画布'));
  expect(summaries.length).toBe(1);
  expect(summaries[0].closest('.rounded-2xl')).not.toBeNull();
  expect(document.body.textContent).not.toContain('<AixUI');
});

it('panelRef 把活的 PanelHandle 递给 useBotChat/useChatBridge（切会话 closePanelForce 座位就位,spec R4 场景一的前提锁）', async () => {
  chat.mockReturnValue(mockDebugChat([{ id: 'm1', role: 'assistant', content: PANEL_TAG }]));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);

  await waitFor(() => expect(document.querySelector('[data-testid="umd-instance"]')).not.toBeNull());
  // useBotChat 收到的第 3 参是真实 Panel ref,且 Panel 挂载后 current 已是活句柄
  // （closePanelForce 由真实 useBotChat 侧的既有效应调用——本次锁的是座位接线）。
  const botChatArgs = chat.mock.calls.at(-1)!;
  const panelRef = botChatArgs[2] as { current: { closePanelForce: () => void } | null };
  expect(panelRef).not.toBeNull();
  await waitFor(() => {
    expect(panelRef.current).not.toBeNull();
    expect(typeof panelRef.current!.closePanelForce).toBe('function');
  });
});

it('副屏开屏后 PanelArea 宽度规则 >0（420px 初始宽注入,真实宿主不落 0 宽——上一版 D8 教训闸门）', async () => {
  chat.mockReturnValue(mockDebugChat([{ id: 'm1', role: 'assistant', content: PANEL_TAG }]));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(document.querySelector('[data-testid="umd-instance"]')).not.toBeNull());

  // styled-components 动态宽度以类规则写入 <style>,jsdom 无布局引擎——以注入的
  // PanelArea 宽度规则断言"非 0 宽开屏"：420px 初始宽规则真实生成（上一版 D8 缺省
  // panelWidth 时此处必然是 0 宽分支）。关闭态 0 宽分支在开屏前短暂存在属正常动态
  // prop 痕迹，不作负向断言（styled-components 类规则残留语义）。
  const styleText = Array.from(document.querySelectorAll('style')).map((el) => el.textContent ?? '').join('\n');
  expect(styleText).toMatch(/width:\s*420px/);
});

it('宽度记忆回读:带持久化拖宽挂载 → 副屏以记忆宽渲染(非 420 回退),刷新恢复链的初值入口', async () => {
  // 真源树锁「记忆值 → panelWidth prop → 渲染宽度规则」整个回读链(非 420 回退)。
  window.localStorage.setItem('botworkshop:debug-panel-width', '556');
  chat.mockReturnValue(mockDebugChat([{ id: 'm1', role: 'assistant', content: PANEL_TAG }]));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(document.querySelector('[data-testid="umd-instance"]')).not.toBeNull());

  const styleText = Array.from(document.querySelectorAll('style')).map((el) => el.textContent ?? '').join('\n');
  // 只做正向断言:styled-components 类规则在同一 jsdom 文档内跨用例残留(更早的 420
  // 用例规则仍在 <style> 里),负向断言必然咬到残留,不代表本次渲染走了 420 回退。
  expect(styleText).toMatch(/width:\s*556px/);
});

it('inputRef 桥座接线:bridge.getInputRef() 定向调试输入框 Sender,insert 可回填（对齐 workspace 双通道之一）', async () => {
  chat.mockReturnValue(mockDebugChat([]));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);

  // Composer 挂载后 senderRef 落定,经 useChatBridge 的 inputRef 同步注册进全局桥——
  // 副屏组件 bridge.getInputRef().insert(text) 即可回填调试输入框（卡片沙箱回填通道）。
  await waitFor(() => {
    expect(mockSenderRefBucket.ref).not.toBeNull();
    expect(mockSenderRefBucket.ref!.current).not.toBeNull();
    expect(chatBridge.getInputRef()).not.toBeNull();
  });
  chatBridge.getInputRef()!.insert('帮我排个期');
  // 常驻代理转发 insert(position 缺省经代理补传,故只锁首参语义)。
  expect(mockSenderRefBucket.insert).toHaveBeenCalled();
  expect(mockSenderRefBucket.insert.mock.calls[0][0]).toBe('帮我排个期');
});
