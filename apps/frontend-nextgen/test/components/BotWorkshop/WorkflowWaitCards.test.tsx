/** @jest-environment jsdom */
import { defaultCapabilities, extendCapabilities } from '@/capabilities';
import { DebugAssistantMessage, getDebugMessageBlocks } from '@/components/BotWorkshop/Editor/DebugChatMessage';
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import { WorkflowWaitCard } from '@/components/WorkflowWaitCards';
import type { BotDomain } from '@/domain/botWorkshop';
import type { WorkflowApprovalDetail } from '@/domain/workflowApproval';
import type { ApprovalWaitCard, HumanWaitCard, WorkflowWaitCardData } from '@/domain/workflowWaitCards';
import { registerSidePanelWiring } from '@/extensions/empty';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { getWorkflowApproval, resolveWorkflowApproval } from '@/services/backendApi/workflowWaitCards';
import { mapBotSessionMessages } from '@/services/workspace/botSessionMessageMapper';
import { botSessionService } from '@/services/workspace/botSessionService';
import type { ChatMessage, TextBlock } from '@tc-chat/core';
import { getPanelContent } from '@tc-chat/ui/es/SidePanelContent';
import '@testing-library/jest-dom';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { TextEncoder } from 'util';

const mockModels = { models: [], activeModelId: null, isLoadingModels: false, selectModel: jest.fn() };
const mockFiles = {
  filesSupported: false,
  command: undefined,
  senderRef: { current: null },
  featureNode: null,
  cancelUploads: jest.fn(),
};

jest.mock('@/services/backendApi/workflowWaitCards', () => ({
  getWorkflowApproval: jest.fn(),
  resolveWorkflowApproval: jest.fn(),
}));
jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));

// Exercise the production registration function, not a probe component or a
// replacement AixUI plugin. Only unrelated task-panel/bootstrap I/O is removed.
jest.mock('@/services/tasks/panel/registerTaskPanel', () => ({ registerTaskPanel: jest.fn() }));
jest.mock('@/components/Workspace/TaskPanelAdapter', () => ({ TaskPanelAdapter: () => null }));
jest.mock('@/components/TaskCards', () => ({ TaskLoopCard: () => null }));
jest.mock('@/services/bcs/UmdPanel', () => ({ registerUmdPanelHandler: jest.fn() }));
jest.mock('@/services/workspace', () => ({ ensureReactGlobal: jest.fn() }));
// DebugChatPanel 会把 chatBridge 单例交给 useChatBridge（卡片沙箱桥接），并经
// useTaskExecuteFromCard 注入 task_ready 执行接管（setTaskExecuteHandler 模块函数），
// 这里替换成满足其接口面的 no-op 桩：不触发真实桥注册，仅免 undefined 崩溃。
jest.mock('@/services/workspace/chatBridge', () => ({
  chatBridge: {
    registerHandler: jest.fn(),
    unregisterHandler: jest.fn(),
    setInputRef: jest.fn(),
  },
  setTaskExecuteHandler: jest.fn(),
}));

// Panel integration retains DebugChatInput, DebugChatComposer and the real SDK
// Sender. Network-backed hooks return stable snapshots so rerenders converge.
jest.mock('@/pages/Workspace/hooks/useBotChat', () => ({ useBotChat: jest.fn() }));
jest.mock('@/pages/Workspace/hooks/useBotModels', () => ({ useBotModels: () => mockModels }));
jest.mock('@/pages/Workspace/hooks/useBotSessionFilesFeature', () => ({
  useBotSessionFilesFeature: () => mockFiles,
}));
jest.mock('@/components/Workspace/TaskComposerMenu', () => ({ ComposerCapabilitiesMenu: () => null }));
jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: { registerRenderScreenLibraries: jest.fn() },
}));
jest.mock('@/services/workspace/botSessionService', () => ({
  ...jest.requireActual('@/services/workspace/botSessionService'),
  botSessionService: { listSessions: jest.fn(), createSession: jest.fn(), clearContext: jest.fn() },
}));

const approval: ApprovalWaitCard = {
  version: 1,
  kind: 'approval',
  flowId: 'flow-online-7',
  nodeId: 'review-7',
  title: '本次运行的结算审批',
  approvalCardId: 14597,
};
const human: HumanWaitCard = {
  version: 1,
  kind: 'human',
  flowId: 'flow-online-7',
  nodeId: 'verify-7',
  title: '本次运行的人工核对',
  markdown: '请核对 **动态产物清单** 与实际数据。',
  sessionKey: 'session-online-7',
  waitId: 'wait-attempt-3',
  fields: [{ name: 'count', label: '本次核对数量', type: 'number', required: true }],
  actions: [
    { action: 'confirm', label: '确认本次产物' },
    { action: 'reject', label: '退回本次产物', inputKeys: [], validateInputs: false },
  ],
  copy: { notePlaceholder: '请补充本次核对说明' },
};
const detail: WorkflowApprovalDetail = {
  id: approval.approvalCardId,
  flowId: approval.flowId,
  nodeId: approval.nodeId,
  workflowId: 'workflow-settlement',
  workflowTitle: '结算核对流程',
  title: approval.title,
  approvalType: 'CUSTOM',
  message: '请审阅 **本次审批依据**。',
  cardFields: [{ label: '待审附件', value: 'settlement-2026-12-10.csv' }],
  approverIds: ['reviewer-7', 'reviewer-8'],
  approverNames: ['当前审核人', '会签审核人'],
  approvalPolicy: 'all',
  approvedBy: [],
  rejectedBy: [],
  status: 'pending',
  deliveryMode: 'card-web',
  createdAt: 100,
  resolvedAt: null,
  isApprover: false,
  fields: [],
  approvers: [],
  policy: 'all',
  opinions: [],
  display: { confirmLabel: '核准本次结算', rejectLabel: '驳回本次结算', notePlaceholder: '本次审批意见' },
};
const hintLines = [
  '等待人工处理：动态批次 settlement-7，不能只保留第一段。',
  '请核对附件与本轮生成的数量，保留全部提示。',
  '本次运行的可执行命令：',
  '/settlement-facade confirm <本次动态备注>',
  '/settlement-facade reject <本次动态理由>',
  '原会话 session-online-7；不要在其他会话提交。',
  '查看本次运行说明',
  '动态提示末行：复核完成后再发送，保留中文与 emoji 😀。',
];
const dynamicHint = [
  hintLines[0],
  '',
  hintLines[1],
  '',
  hintLines[2],
  '',
  `- \`${hintLines[3]}\``,
  `- \`${hintLines[4]}\``,
  '',
  `> ${hintLines[5]}`,
  '',
  `[${hintLines[6]}](/workflows/flow-online-7?attempt=3)`,
  '',
  hintLines[7],
].join('\n');
const payloads = [approval, human];
const shapes = ['content', 'live blocks', 'persisted history'] as const;
type MessageShape = (typeof shapes)[number];
const getApproval = jest.mocked(getWorkflowApproval);
const resolveApproval = jest.mocked(resolveWorkflowApproval);
const mockSend = jest.fn();
const mockStop = jest.fn();
const bridgeInput = { getValue: jest.fn(() => ''), insert: jest.fn<void, [string]>(), focus: jest.fn() };
const bridge = {
  getInputRef: jest.fn((): typeof bridgeInput | null => null),
  submit: jest.fn(),
  send: jest.fn(),
  sendMessage: jest.fn(),
};
const clipboardWrite = jest.fn<Promise<void>, [string]>();
const originalClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
const originalBridge = Object.getOwnPropertyDescriptor(window, 'aixBridge');

function marker(data: unknown): string {
  return `<AixUI component="workflowWait.WaitCard">${JSON.stringify(data)}</AixUI>`;
}
function textBlock(content: string): TextBlock {
  return { type: 'text', content };
}
function message(text: string, shape: MessageShape): ChatMessage {
  if (shape === 'persisted history') {
    // Use the same history mapping as useBotChat, including duplicate content +
    // blocks. Rendering both sources would duplicate the card and every hint.
    return mapBotSessionMessages([
      {
        message_id: 'assistant-wait-7',
        session_id: human.sessionKey,
        role: 'assistant',
        content: text,
        gmt_create: '2026-12-10T12:00:00Z',
      },
    ])[0];
  }
  return {
    id: 'assistant-wait-7',
    role: 'assistant',
    status: shape === 'live blocks' ? 'streaming' : 'done',
    content: shape === 'live blocks' ? '' : text,
    ...(shape === 'live blocks' ? { blocks: [textBlock(text)] } : {}),
  };
}
function assistant(text: string, shape: MessageShape = 'content') {
  return (
    <DebugAssistantMessage
      blocks={getDebugMessageBlocks(message(text, shape))}
      botName="线上结算 Bot"
      avatarUrl=""
      isStreaming={shape === 'live blocks'}
    />
  );
}
function cardLabel(card: WorkflowWaitCardData) {
  return card.kind === 'approval' ? '工作流审批卡片' : '工作流人工确认卡片';
}
async function readyCard(card: WorkflowWaitCardData) {
  const element = await screen.findByLabelText(cardLabel(card));
  await within(element).findByRole('button', { name: card.kind === 'approval' ? '核准本次结算' : '确认本次产物' });
  expect(screen.getAllByLabelText(cardLabel(card))).toHaveLength(1);
  return element;
}
function expectCompleteHintAfter(card: HTMLElement) {
  let previous = card;
  for (const line of hintLines) {
    const matches = screen.getAllByText(line, { exact: true });
    expect(matches).toHaveLength(1);
    expect(card).not.toContainElement(matches[0]);
    expect(previous.compareDocumentPosition(matches[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    previous = matches[0];
  }
  expect(screen.getByRole('link', { name: hintLines[6] })).toHaveAttribute(
    'href',
    '/workflows/flow-online-7?attempt=3',
  );
}
function expectNoChatSend() {
  expect(mockSend).not.toHaveBeenCalled();
  expect(bridge.submit).not.toHaveBeenCalled();
  expect(bridge.send).not.toHaveBeenCalled();
  expect(bridge.sendMessage).not.toHaveBeenCalled();
}
function decodeCommand(command: string) {
  expect(command).toMatch(/^\/workflow respond [A-Za-z0-9_-]+$/);
  return JSON.parse(Buffer.from(command.slice('/workflow respond '.length), 'base64url').toString('utf8'));
}

beforeAll(() => {
  Object.assign(globalThis, { TextEncoder });
  HTMLElement.prototype.scrollIntoView = jest.fn();
  registerSidePanelWiring();
});
beforeEach(() => {
  jest.clearAllMocks();
  getApproval.mockReset().mockResolvedValue(detail);
  resolveApproval.mockReset();
  clipboardWrite.mockReset().mockResolvedValue(undefined);
  bridge.getInputRef.mockReturnValue(null);
  bridgeInput.getValue.mockReturnValue('');
  Object.defineProperty(window, 'aixBridge', { configurable: true, writable: true, value: bridge });
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: clipboardWrite } });
  extendCapabilities({
    getHumanIdentity: () => ({
      status: 'available',
      value: { userId: 'reviewer-7', displayName: '当前审核人', online: true },
    }),
  });
});
afterEach(() => {
  // Unmount before clearing spies: this also aborts approval reads and timers.
  cleanup();
  extendCapabilities({ getHumanIdentity: defaultCapabilities.getHumanIdentity });
  if (originalBridge) Object.defineProperty(window, 'aixBridge', originalBridge);
  else Reflect.deleteProperty(window, 'aixBridge');
  if (originalClipboard) Object.defineProperty(navigator, 'clipboard', originalClipboard);
  else Reflect.deleteProperty(navigator, 'clipboard');
});

async function renderWaitCardWithHint(card: WorkflowWaitCardData, shape: MessageShape) {
  expect(getPanelContent('workflowWait.WaitCard')).toBe(WorkflowWaitCard);
  const text = `${marker(card)}\n\n${dynamicHint}`;
  const source = message(text, shape);
  const before = JSON.stringify(source);
  render(
    <DebugAssistantMessage
      blocks={getDebugMessageBlocks(source)}
      botName="线上结算 Bot"
      avatarUrl=""
      isStreaming={shape === 'live blocks'}
    />,
  );
  const element = await readyCard(card);
  expect(within(element).getByText(card.title)).toBeVisible();
  expectCompleteHintAfter(element);
  expect(JSON.stringify(source)).toBe(before);
  expect(resolveApproval).not.toHaveBeenCalled();
  expect(bridge.getInputRef).not.toHaveBeenCalled();
  expect(clipboardWrite).not.toHaveBeenCalled();
  expectNoChatSend();
  return element;
}

it.each(shapes)(
  'online debug renders the real approval card from %s with the ENTIRE hint once below it',
  async (shape) => {
    const element = await renderWaitCardWithHint(approval, shape);
    expect(within(element).getByText('settlement-2026-12-10.csv')).toBeVisible();
    expect(within(element).getByText('本次审批依据')).toBeVisible();
    expect(getApproval).toHaveBeenCalledWith(14597, expect.any(AbortSignal));
  },
);

it.each(shapes)(
  'online debug renders the real human card from %s with the ENTIRE hint once below it',
  async (shape) => {
    const element = await renderWaitCardWithHint(human, shape);
    expect(within(element).getByText('动态产物清单')).toBeVisible();
    expect(within(element).getByPlaceholderText('请补充本次核对说明')).toBeVisible();
    expect(getApproval).not.toHaveBeenCalled();
  },
);

it.each(payloads)('$kind card and hint also survive separate live text blocks', async (card) => {
  const source = message('stale content must not replace live blocks', 'content');
  source.blocks = [textBlock(marker(card)), textBlock(dynamicHint)];
  render(<DebugAssistantMessage blocks={getDebugMessageBlocks(source)} botName="线上结算 Bot" avatarUrl="" isStreaming />);
  expectCompleteHintAfter(await readyCard(card));
  expect(screen.queryByText('stale content must not replace live blocks')).not.toBeInTheDocument();
  expect(resolveApproval).not.toHaveBeenCalled();
  expectNoChatSend();
});

it.each([
  ['unsupported version', JSON.stringify({ ...approval, version: 99 })],
  ['invalid approval reference', JSON.stringify({ ...approval, approvalCardId: -1 })],
  ['invalid human fields', JSON.stringify({ ...human, fields: [{ name: 'count', label: '数量', type: 'object' }] })],
  ['malformed JSON', '{"version":1,"kind":"approval",'],
])('invalid card (%s) leaves a useful fallback plus every original hint line', async (_name, raw) => {
  render(assistant(`<AixUI component="workflowWait.WaitCard">${raw}</AixUI>\n\n${dynamicHint}`, 'persisted history'));
  const error = await screen.findByRole('alert');
  expect(error).toHaveTextContent('工作流卡片数据无效，请使用卡片下方的原始提示或命令。');
  expectCompleteHintAfter(error);
  expect(screen.queryByLabelText('工作流审批卡片')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('工作流人工确认卡片')).not.toBeInTheDocument();
  expect(getApproval).not.toHaveBeenCalled();
  expect(resolveApproval).not.toHaveBeenCalled();
  expect(bridge.getInputRef).not.toHaveBeenCalled();
  expectNoChatSend();
});

it.each(payloads)(
  '$kind streamed marker hides incomplete JSON, then renders once without dropping later hint chunks',
  async (card) => {
    const opening = '<AixUI component="workflowWait.WaitCard">';
    const json = JSON.stringify(card);
    const view = render(assistant(opening + json.slice(0, Math.floor(json.length / 2)), 'live blocks'));
    expect(screen.getByRole('status', { name: '线上结算 Bot 正在回复' })).toBeVisible();
    expect(screen.queryByLabelText(cardLabel(card))).not.toBeInTheDocument();
    expect(view.container).not.toHaveTextContent(card.flowId);
    expect(view.container).not.toHaveTextContent('"version"');
    expect(getApproval).not.toHaveBeenCalled();
    view.rerender(assistant(opening + json, 'live blocks'));
    expect(screen.queryByLabelText(cardLabel(card))).not.toBeInTheDocument();
    expect(getApproval).not.toHaveBeenCalled();
    view.rerender(assistant(`${marker(card)}\n\n${hintLines[0]}`, 'live blocks'));
    await readyCard(card);
    expect(screen.getAllByText(hintLines[0])).toHaveLength(1);
    view.rerender(assistant(`${marker(card)}\n\n${dynamicHint}`, 'live blocks'));
    expectCompleteHintAfter(await readyCard(card));
    view.rerender(assistant(`${marker(card)}\n\n${dynamicHint}`, 'persisted history'));
    expectCompleteHintAfter(await readyCard(card));
    expect(screen.queryByRole('status', { name: '线上结算 Bot 正在回复' })).not.toBeInTheDocument();
    expect(resolveApproval).not.toHaveBeenCalled();
    expect(bridge.getInputRef).not.toHaveBeenCalled();
    expectNoChatSend();
  },
);

it.each([
  { action: 'approve' as const, label: '核准本次结算', status: 'approved' as const, statusText: '已通过' },
  { action: 'reject' as const, label: '驳回本次结算', status: 'rejected' as const, statusText: '已驳回' },
])(
  'approval $action is explicit, sends only action/comment, and retains the dynamic hint',
  async ({ action, label, status, statusText }) => {
    resolveApproval.mockResolvedValue({
      ok: true,
      action,
      status,
      approvedBy: action === 'approve' ? ['reviewer-7'] : [],
      rejectedBy: action === 'reject' ? ['reviewer-7'] : [],
      comment: '本轮意见 😀',
    });
    render(assistant(`${marker(approval)}\n\n${dynamicHint}`, 'persisted history'));
    const card = await readyCard(approval);
    expect(resolveApproval).not.toHaveBeenCalled();
    fireEvent.change(within(card).getByLabelText('审批意见（选填）'), { target: { value: '本轮意见 😀' } });
    fireEvent.click(within(card).getByRole('button', { name: label }));
    expect(await within(card).findByText(statusText)).toBeVisible();
    expect(resolveApproval).toHaveBeenCalledTimes(1);
    expect(resolveApproval).toHaveBeenCalledWith(14597, { action, comment: '本轮意见 😀' });
    expectCompleteHintAfter(card);
    expect(bridge.getInputRef).not.toHaveBeenCalled();
    expectNoChatSend();
  },
);

it('a rejected approval read is not actionable and never hides the original commands', async () => {
  getApproval.mockRejectedValue(new Error('当前登录会话无审批读取权限'));
  render(assistant(`${marker(approval)}\n\n${dynamicHint}`));
  const error = await screen.findByRole('alert');
  expect(error).toHaveTextContent('当前登录会话无审批读取权限');
  expect(screen.queryByRole('button', { name: '核准本次结算' })).not.toBeInTheDocument();
  expectCompleteHintAfter(screen.getByLabelText(cardLabel(approval)));
  expect(resolveApproval).not.toHaveBeenCalled();
  expectNoChatSend();
});

it('human confirm validates required fields, copies the exact response, and still requires send', async () => {
  render(assistant(`${marker(human)}\n\n${dynamicHint}`, 'persisted history'));
  const card = await readyCard(human);
  fireEvent.click(within(card).getByRole('button', { name: '确认本次产物' }));
  expect(await within(card).findByRole('alert')).toHaveTextContent('请填写本次核对数量');
  expect(clipboardWrite).not.toHaveBeenCalled();
  expect(bridge.getInputRef).not.toHaveBeenCalled();
  fireEvent.change(within(card).getByRole('spinbutton', { name: '本次核对数量' }), { target: { value: '0' } });
  fireEvent.change(within(card).getByLabelText('备注（选填）'), { target: { value: '本次核对 😀' } });
  fireEvent.click(within(card).getByRole('button', { name: '确认本次产物' }));
  expect(await within(card).findByText(/命令已复制.*待发送，不代表已确认/)).toBeVisible();
  const command = (within(card).getByLabelText('待发送命令') as HTMLTextAreaElement).value;
  expect(clipboardWrite).toHaveBeenCalledTimes(1);
  expect(clipboardWrite).toHaveBeenCalledWith(command);
  expect(decodeCommand(command)).toEqual({
    version: 1,
    flowId: human.flowId,
    nodeId: human.nodeId,
    waitId: human.waitId,
    action: 'confirm',
    input: { count: 0 },
    note: '本次核对 😀',
  });
  expect(within(card).getByText('待确认')).toBeVisible();
  expectCompleteHintAfter(card);
  expect(getApproval).not.toHaveBeenCalled();
  expect(resolveApproval).not.toHaveBeenCalled();
  expectNoChatSend();
});

it('human reject may prepare an existing empty bridge input, but never owns it or sends', async () => {
  bridge.getInputRef.mockReturnValue(bridgeInput);
  const getInputRef = bridge.getInputRef;
  render(assistant(`${marker(human)}\n\n${dynamicHint}`));
  const card = await readyCard(human);
  expect(Reflect.get(window, 'aixBridge')).toBe(bridge);
  expect(bridge.getInputRef).toBe(getInputRef);
  expect(bridgeInput.insert).not.toHaveBeenCalled();
  fireEvent.click(within(card).getByRole('button', { name: '退回本次产物' }));
  expect(await within(card).findByText(/命令已填入空输入框.*待发送，不代表已确认/)).toBeVisible();
  expect(bridgeInput.insert).toHaveBeenCalledTimes(1);
  expect(decodeCommand(bridgeInput.insert.mock.calls[0][0])).toEqual({
    version: 1,
    flowId: human.flowId,
    nodeId: human.nodeId,
    waitId: human.waitId,
    action: 'reject',
    input: {},
  });
  expect(bridgeInput.focus).toHaveBeenCalledTimes(1);
  expect(clipboardWrite).not.toHaveBeenCalled();
  expect(Reflect.get(window, 'aixBridge')).toBe(bridge);
  expect(bridge.getInputRef).toBe(getInputRef);
  expectCompleteHintAfter(card);
  expect(resolveApproval).not.toHaveBeenCalled();
  expectNoChatSend();
});

it('human preserves an existing workspace draft and copies instead of overwriting or auto-sending', async () => {
  bridge.getInputRef.mockReturnValue(bridgeInput);
  bridgeInput.getValue.mockReturnValue('现有工作区草稿');
  render(assistant(`${marker(human)}\n\n${dynamicHint}`));
  const card = await readyCard(human);
  fireEvent.click(within(card).getByRole('button', { name: '退回本次产物' }));
  expect(await within(card).findByText(/命令已复制，原有草稿保持不变/)).toBeVisible();
  expect(clipboardWrite).toHaveBeenCalledTimes(1);
  expect(bridgeInput.insert).not.toHaveBeenCalled();
  expect(bridgeInput.getValue()).toBe('现有工作区草稿');
  expectCompleteHintAfter(card);
  expectNoChatSend();
});

it('human clipboard failure exposes a manual command and original session, without claiming completion', async () => {
  Reflect.deleteProperty(window, 'aixBridge');
  clipboardWrite.mockRejectedValue(new Error('浏览器拒绝剪贴板访问'));
  render(assistant(`${marker(human)}\n\n${dynamicHint}`));
  const card = await readyCard(human);
  fireEvent.click(within(card).getByRole('button', { name: '退回本次产物' }));
  expect(await within(card).findByText(/请手动复制下方命令.*待发送，不代表已确认/)).toBeVisible();
  expect(Reflect.has(window, 'aixBridge')).toBe(false);
  expect(within(card).getByLabelText('待发送命令')).toHaveAttribute('readonly');
  expect(within(card).getByText(/请核对后在原会话 session-online-7 发送命令/)).toBeVisible();
  expect(within(card).getByText('待确认')).toBeVisible();
  expectCompleteHintAfter(card);
  expect(resolveApproval).not.toHaveBeenCalled();
  expectNoChatSend();
});

async function renderOnlinePanel(card: WorkflowWaitCardData) {
  jest.mocked(botSessionService.listSessions).mockResolvedValue({
    ok: true,
    data: [
      {
        sessionId: human.sessionKey,
        botId: 'settlement-bot',
        title: '线上核对',
        messageCount: 1,
        gmtCreate: '',
        gmtModified: '',
      },
    ],
  });
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages: [message(`${marker(card)}\n\n${dynamicHint}`, 'persisted history')], isRequesting: false },
    connectionStatus: 'connected',
    send: mockSend,
    stop: mockStop,
    reloadHistory: jest.fn(),
  } as unknown as ReturnType<typeof useBotChat>);
  const getInputRef = bridge.getInputRef;
  const placeholder = '正式运行的服务Bot请在“对话”中使用';
  const view = render(
    <DebugChatPanel
      bot={
        {
          id: 'settlement-bot',
          name: '线上结算 Bot',
          ownerId: 'owner-7',
          lifecycle: 'running',
          serviceMode: 'service',
        } as BotDomain
      }
      authenticatedUserId="reviewer-7"
      runtimeStage="online"
      composerDisabled
      composerDisabledPlaceholder={placeholder}
    />,
  );
  const element = await readyCard(card);
  expectCompleteHintAfter(element);
  await waitFor(() =>
    expect(view.container.querySelector('[data-placeholder]')).toHaveAttribute('data-placeholder', placeholder),
  );
  const input = view.container.querySelector('[data-placeholder]')!;
  expect(input).toHaveAttribute('contenteditable', 'false');
  expect(jest.mocked(useBotChat).mock.calls.at(-1)?.[0]).toMatchObject({ runtimeStage: 'online', botType: 'service' });
  expect(Reflect.get(window, 'aixBridge')).toBe(bridge);
  expect(bridge.getInputRef).toBe(getInputRef);
  expect(bridge.getInputRef).not.toHaveBeenCalled();
  return { element, input, getInputRef };
}

function expectOnlineComposerDoesNotSend(input: Element) {
  fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });
  expect(resolveApproval).not.toHaveBeenCalled();
  expect(botSessionService.createSession).not.toHaveBeenCalled();
  expect(botSessionService.clearContext).not.toHaveBeenCalled();
  expectNoChatSend();
}

it('online DebugChatPanel keeps composerDisabled while displaying the real approval card', async () => {
  const { input } = await renderOnlinePanel(approval);
  expectOnlineComposerDoesNotSend(input);
});

it('online DebugChatPanel keeps composerDisabled while preparing the real human card response', async () => {
  const { element, input, getInputRef } = await renderOnlinePanel(human);
  fireEvent.click(within(element).getByRole('button', { name: '退回本次产物' }));
  expect(await within(element).findByText(/命令已复制.*待发送，不代表已确认/)).toBeVisible();
  expect(input).toHaveAttribute('contenteditable', 'false');
  expect(Reflect.get(window, 'aixBridge')).toBe(bridge);
  expect(bridge.getInputRef).toBe(getInputRef);
  expectOnlineComposerDoesNotSend(input);
});
