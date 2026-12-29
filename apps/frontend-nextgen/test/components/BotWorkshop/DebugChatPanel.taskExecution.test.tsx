/**
 * @jest-environment jsdom
 *
 * 调试对话 task_ready「确认」编排接线回归（openspec debug-chat-task-execution）：
 * 不 mock chatBridge——拦截层（模块级 submit 包装 + setTaskExecuteHandler 单槽）与
 * useChatBridge handler 注册都必须走真实链路，只 mock useBotChat（消息/直发面）与
 * executeTaskService（后端边界）。演示脚本（runTaskPreflightMock）用中性任务字段
 * 保持不命中，避免 3 秒停顿拖慢测试。
 */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import { DEBUG_PANEL_WIDTH_STORAGE_KEY } from '@/components/BotWorkshop/Editor/DebugChatPanelSlot';
import { executeTaskService } from '@/services/tasks/taskService';
import { chatBridge } from '@/services/workspace/chatBridge';
import type { TaskRecord } from '@/domain/tasks/models';
import type { BotDomain } from '@/domain/botWorkshop';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { useBotSessionFileUpload } from '@/pages/Workspace/hooks/useBotSessionFileUpload';
import { botSessionService } from '@/services/workspace/botSessionService';
import { clearBotModelCache } from '@/services/workspace/botModelCache';
import { useWorkspaceStore } from '@/stores/workspaceStore';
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
// 后端边界:编排链在 executeTaskService 收口,其余导出走真实实现。
jest.mock('@/services/tasks/taskService', () => ({
  ...jest.requireActual('@/services/tasks/taskService'),
  executeTaskService: jest.fn(),
}));
jest.mock('sonner', () => ({
  toast: { info: jest.fn(), success: jest.fn(), error: jest.fn() },
}));
jest.mock('@/components/Workspace/TaskEscortPanel', () => ({
  TaskEscortPanel: () => null,
}));
// 同 sidePanel.test:替身 Composer 保证输入链轻量,且提供 session 就绪的可观察锚。
jest.mock('@/components/BotWorkshop/Editor/DebugChatComposer', () => ({
  DebugChatComposer: () => <div data-testid="composer" />,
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
const executeTask = jest.mocked(executeTaskService);
const toastError = jest.mocked(jest.requireMock('sonner').toast.error as jest.Mock);

/** 中性 task JSON:命中「周年/护理」演示脚本字面的组合,保持 preflight 不介入。 */
const TASK_JSON = { title: '排期整理', goal: '把 Q1 排期整理成表', deliverables: ['排期表'] };

const record: TaskRecord = {
  task_id: 'task-1',
  task_info: {
    task_spec: {
      context: { title: '排期整理', background: '', extend_props: {} },
      goal: { objective: '把 Q1 排期整理成表', acceptances: [] },
    },
    source_type: 'bot',
    owner_user_id: '197262',
    owner_bot_id: 'default:197262',
    task_type: 'dynamic',
    execution_config: { task_type: 'dynamic' },
  },
  status: 'EXECUTING',
  create_time: '2026-12-29T10:00:00.000Z',
  finish_time: null,
};

/** onRequest 捕获桶:execute 成功后 TaskLoopView 副屏消息与透传普通消息都落这里。 */
function mockDebugChat(onRequest: jest.Mock) {
  return {
    chat: { messages: [], isRequesting: false, onRequest, abort: jest.fn() },
    connectionStatus: 'connected' as const,
    send: jest.fn(),
    stop: jest.fn(),
    historyReady: true,
  } as unknown as ReturnType<typeof useBotChat>;
}

beforeEach(() => {
  jest.mocked(useBotSessionFileUpload).mockReturnValue({ tasks: [], isUploading: false,
    stageFiles: jest.fn(), submit: jest.fn(), removeTask: jest.fn(), cancelAll: jest.fn(),
  });
  clearBotModelCache();
  jest.clearAllMocks();
  sessions.mockResolvedValue({ ok: true, data: [{
    sessionId: 's1', botId: 'default:197262', title: 'Debug', messageCount: 0, gmtCreate: '', gmtModified: '',
  }] });
  models.mockResolvedValue({ ok: true, data: [] });
});

afterEach(() => {
  useWorkspaceStore.setState({ activeIdentityId: null });
});

it('「确认」触发真实编排:execute 上下文定向调试映射(D2),TaskLoopView 副屏消息入当前会话,不透传普通消息', async () => {
  const onRequest = jest.fn();
  chat.mockReturnValue(mockDebugChat(onRequest));
  executeTask.mockResolvedValue(record);
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  // session 加载完成、Composer 挂载 = 编排 handler(其 effect 与本组件同期生效)已注册。
  await waitFor(() => expect(document.querySelector('[data-testid="composer"]')).not.toBeNull());

  chatBridge.submit('执行任务', { __taskAction: 'execute', task: TASK_JSON });

  await waitFor(() => expect(executeTask).toHaveBeenCalledTimes(1));
  // D2 上下文映射:source_type/owner_user_id=调试者/owner_bot_id=会话侧复合 botId/main_session。
  const args = executeTask.mock.calls[0][0];
  expect(args.ctx).toMatchObject({
    sourceType: 'bot', ownerUserId: '197262', ownerBotId: 'default:197262',
    mainSessionId: 's1', mainSessionName: 'Debug',
  });
  expect(args.form.objective).toBe('把 Q1 排期整理成表');
  // 副屏消息经 submitPanelMessage 进当前调试会话,携带 task_id 派生的 TaskLoopView 组件标签。
  await waitFor(() => {
    expect(onRequest).toHaveBeenCalledTimes(1);
    expect(onRequest.mock.calls[0][0]).toMatchObject({ content: expect.stringContaining('taskPanel.TaskLoopView'), sessionId: 's1' });
  });
  // 拦截层消化暗号:「执行任务」四个字不作为普通消息进对话流。
  expect(onRequest.mock.calls[0][0].content).not.toContain('执行任务');
});

it('执行失败走 toast 且 in-flight 释放,不残留半初始化状态', async () => {
  const onRequest = jest.fn();
  chat.mockReturnValue(mockDebugChat(onRequest));
  executeTask.mockRejectedValueOnce(new Error('任务接口错误码 500')).mockResolvedValueOnce(record);
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(document.querySelector('[data-testid="composer"]')).not.toBeNull());

  chatBridge.submit('执行任务', { __taskAction: 'execute', task: TASK_JSON });
  await waitFor(() => expect(executeTask).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(toastError).toHaveBeenCalledWith('任务接口错误码 500'));
  // 失败路径不发 TaskLoopView 副屏消息。
  expect(onRequest).not.toHaveBeenCalled();

  // in-flight 锁已释放:下一次「确认」重新走完整编排。
  chatBridge.submit('执行任务', { __taskAction: 'execute', task: TASK_JSON });
  await waitFor(() => expect(executeTask).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(onRequest).toHaveBeenCalledTimes(1));
});

it('执行中持续「确认」被 in-flight 锁吸收,不产生重复任务', async () => {
  const onRequest = jest.fn();
  chat.mockReturnValue(mockDebugChat(onRequest));
  let release!: (value: TaskRecord) => void;
  executeTask.mockImplementation(() => new Promise<TaskRecord>((resolve) => { release = resolve; }));
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(document.querySelector('[data-testid="composer"]')).not.toBeNull());

  chatBridge.submit('执行任务', { __taskAction: 'execute', task: TASK_JSON });
  chatBridge.submit('执行任务', { __taskAction: 'execute', task: TASK_JSON });
  await waitFor(() => expect(executeTask).toHaveBeenCalledTimes(1));
  expect(executeTask).toHaveBeenCalledTimes(1);
  release(record);
  await waitFor(() => expect(onRequest).toHaveBeenCalledTimes(1));
});

it('TaskLoopView 开屏消息注入调试记忆宽作 tab defaultWidth(优先级遮蔽修复)', async () => {
  // SDK 解析序:tab 自带 defaultWidth > 容器级拖宽/panelWidth——tab 不带记忆宽则拖宽永远被
  // 420 压住(workspace panelWidthMemory 背景注同款)。此处锁注入链:开屏 tab 带调试键的恢复宽。
  window.localStorage.setItem(DEBUG_PANEL_WIDTH_STORAGE_KEY, '600');
  const onRequest = jest.fn();
  chat.mockReturnValue(mockDebugChat(onRequest));
  executeTask.mockResolvedValue(record);
  render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(document.querySelector('[data-testid="composer"]')).not.toBeNull());

  chatBridge.submit('执行任务', { __taskAction: 'execute', task: TASK_JSON });
  await waitFor(() => expect(onRequest).toHaveBeenCalledTimes(1));
  expect(onRequest.mock.calls[0][0].content).toContain('"defaultWidth":600');
});

it('非 __taskAction 消息零噪音透传(口径不变),卸载后执行接管释放', async () => {
  const onRequest = jest.fn();
  chat.mockReturnValue(mockDebugChat(onRequest));
  executeTask.mockResolvedValue(record);
  const { unmount } = render(<DebugChatPanel bot={bot} authenticatedUserId="197262" />);
  await waitFor(() => expect(document.querySelector('[data-testid="composer"]')).not.toBeNull());

  // 普通卡片消息(暂存/丢弃等):透传为普通消息,编排不介入。
  chatBridge.submit('暂存任务');
  await waitFor(() => expect(onRequest).toHaveBeenCalledWith(expect.objectContaining({ content: '暂存任务' })));
  expect(executeTask).not.toHaveBeenCalled();

  // 卸载后 handler 置 null:执行动作不再被调试页接管(execute 不再触发;
  // 透传侧无 handler 亦是静默空操作,不会误发消息)。
  unmount();
  chatBridge.submit('执行任务', { __taskAction: 'execute', task: TASK_JSON });
  chatBridge.submit('丢弃任务');
  await Promise.resolve();
  expect(executeTask).not.toHaveBeenCalled();
  expect(onRequest).toHaveBeenCalledTimes(1);
});
