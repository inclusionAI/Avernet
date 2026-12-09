/** @jest-environment jsdom */
import { DebugChatPanel } from '@/components/BotWorkshop/Editor/DebugChatPanel';
import type { BotDomain } from '@/domain/botWorkshop';
import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import { useBotChat } from '@/pages/Workspace/hooks/useBotChat';
import { mapOverviewDetailedRun } from '@/services/taskEscortParity/overviewMapper';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import { botSessionService } from '@/services/workspace/botSessionService';
import type { ChatMessage } from '@tc-chat/core';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { History } from 'history';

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
jest.mock('@/services/taskEscortParity/overviewService', () => ({
  overviewService: { runDetail: jest.fn(), runSnapshot: jest.fn().mockRejectedValue(new Error('No snapshot')) },
}));
// Probe the real drawer's navigation inputs; keep the real Bubble, SDK plugins and card.
jest.mock('@/components/Workspace/TaskEscortPanel', () => ({
  TaskEscortPanel: ({ open, history, onClose }: { open: boolean; history: History; onClose: () => void }) =>
    open ? (
      <div role="dialog" aria-label="任务护航" data-route={history.createHref(history.location)}>
        <button type="button" onClick={onClose}>关闭任务护航</button>
      </div>
    ) : null,
}));

const bot = { id: 'debug-bot', name: 'Debug Bot', ownerId: '842', lifecycle: 'running' } as BotDomain;
const humanId = '917';
const reference = '<AixUI component="workflow.WorkflowRunCard">{"schemaVersion":1,"kind":"workflow-run","workflowId":"wf","flowId":"run"}</AixUI>';
const message = (id: string, content: string, hasBlocks = true): ChatMessage => ({
  id, role: 'assistant', content, ...(hasBlocks ? { blocks: [{ type: 'text', content }] } : {}),
} as ChatMessage);
const read = jest.mocked(overviewService.runDetail);

function chat(messages: ChatMessage[], historyReady = true, isRequesting = false) {
  jest.mocked(useBotChat).mockReturnValue({
    chat: { messages, isRequesting }, historyReady, connectionStatus: 'connected',
  } as unknown as ReturnType<typeof useBotChat>);
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(botSessionService.listSessions).mockResolvedValue({
    ok: true, data: [{ sessionId: 'session', botId: bot.id, title: 'History', messageCount: 2, gmtCreate: '', gmtModified: '' }],
  });
  read.mockResolvedValue({
    run: mapOverviewDetailedRun({ flow_id: 'run', workflow_id: 'wf', workflow_title: 'Debug workflow', status: 'succeeded' }),
    nodes: [],
  });
});

test('history renders one local card and opens the exact Task Escort run without changing the page URL', async () => {
  chat([message('first', `Workflow started\n\n${reference}`, false), message('repeat', reference)]);
  const address = window.location.href;
  const { rerender } = render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
  expect(await screen.findByText('Debug workflow', { exact: false })).toBeVisible();
  expect(screen.getByText('Workflow started')).toBeVisible();
  expect(screen.getAllByRole('region', { name: '工作流运行卡片' })).toHaveLength(1);
  expect(read).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledWith('wf', 'run', { user_id: humanId }, expect.any(AbortSignal));

  fireEvent.click(screen.getByRole('button', { name: '查看详情' }));
  const drawer = screen.getByRole('dialog', { name: '任务护航' });
  const target = new URL(drawer.getAttribute('data-route') ?? '', address);
  expect(target.pathname).toBe(TASK_ESCORT_PATH);
  expect(Object.fromEntries(target.searchParams)).toEqual({ tab: 'overview', view: 'runs', workflowId: 'wf', runId: 'run' });
  expect(window.location.href).toBe(address);

  fireEvent.click(screen.getByRole('button', { name: '关闭任务护航' }));
  expect(drawer).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '查看详情' }));
  chat([], false);
  rerender(<DebugChatPanel bot={bot} authenticatedUserId="918" />);
  expect(screen.queryByRole('dialog', { name: '任务护航' })).not.toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(1);
});

test('an incomplete or rejected reserved tag does not invoke the SDK card loader; legacy cards still render', async () => {
  const sdk = jest.requireActual('@tc-chat/ui/es/MarkdownRender/plugins/components/AixUiComponent');
  const mount = jest.spyOn(sdk, 'AixUiComponent').mockImplementation(() => <div>Legacy card</div>);
  try {
    const partial = reference.replace('</AixUI>', '');
    const legacy = '<AixUI component="legacy.Result">{}</AixUI>';
    chat([message('legacy', legacy), message('unsupported', reference.replace('"schemaVersion":1', '"schemaVersion":2')), message('stream', partial)], true, true);
    const { rerender } = render(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
    await screen.findByText('Legacy card');
    await waitFor(() => expect(screen.getByText(/"schemaVersion":2/)).toBeInTheDocument());
    expect(screen.queryByRole('region', { name: '工作流运行卡片' })).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();

    chat([message('stream', reference)], true, true);
    rerender(<DebugChatPanel bot={bot} authenticatedUserId={humanId} />);
    await screen.findByText('Debug workflow', { exact: false });
    expect(read).toHaveBeenCalledTimes(1);
    const componentNames = mount.mock.calls.map(([props]) =>
      props && typeof props === 'object' && 'data-component' in props ? props['data-component'] : undefined,
    );
    expect(componentNames).toEqual(['legacy.Result']);
  } finally {
    mount.mockRestore();
  }
});
