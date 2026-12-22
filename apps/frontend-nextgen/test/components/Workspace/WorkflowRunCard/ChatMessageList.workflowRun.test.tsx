/** @jest-environment jsdom */
import { ChatMessageList } from '@/components/Workspace/ChatPanel/ChatMessageList';
import { workflowRunAixUiPlugin } from '@/components/Workspace/WorkflowRunCard/markdownPlugin';
import { RunSummaryHeader } from '@/pages/TaskEscort/parity/overview/RunSummaryHeader';
import { mapOverviewDetailedRun, mapOverviewNode } from '@/services/taskEscortParity/overviewMapper';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import type { Block, ChatMessage } from '@tc-chat/core';
import { MarkdownRenderer } from '@tc-chat/ui/es/MarkdownRender';
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import React from 'react';

jest.mock('@/services/taskEscortParity/overviewService', () => ({
  overviewService: { runDetail: jest.fn(), runSnapshot: jest.fn().mockRejectedValue(new Error('快照不可用')) },
}));
jest.mock('@tc-chat/ui/es/ChatLayout', () => {
  const React = require('react');
  return {
    ChatLayout: {
      List: ({
        messages,
        renderItem,
      }: {
        messages: ChatMessage[];
        renderItem: (m: ChatMessage, i: number) => React.ReactNode;
      }) => (
        <>
          {messages.map((m, i) => (
            <React.Fragment key={m.id}>{renderItem(m, i)}</React.Fragment>
          ))}
        </>
      ),
    },
  };
});
jest.mock('@/pages/Workspace/hooks/useHistoryPrependAnchor', () => ({ useHistoryPrependAnchor: () => undefined }));
jest.mock('@/pages/Workspace/hooks/useStickToBottom', () => ({ useStickToBottom: () => undefined }));
jest.mock('@/components/Workspace/MessageInteractionToolbar', () => ({
  MessageCopyAction: ({ onCopy }: { onCopy: () => void }) => (
    <button type="button" onClick={onCopy}>
      copy
    </button>
  ),
  MessageInteractionToolbar: () => null,
  MessageSelectionToolbar: () => null,
}));
// Keep the real Bubble, MessageRenderer and MarkdownRenderer. Only tool/file leaves are probes.
let mockTools: unknown[] = [],
  mockFiles: unknown[] = [];
jest.mock('@tc-chat/ui/es/ToolExecutionView', () => ({
  ToolExecutionView: (props: unknown) => {
    mockTools.push(props);
    return <div>existing tool</div>;
  },
}));
jest.mock('@tc-chat/ui/es/FileCard', () => ({
  FileCard: ({ block }: { block: unknown }) => {
    mockFiles.push(block);
    return <div>existing file</div>;
  },
}));

const sdkComponent = (props: unknown) =>
  props && typeof props === 'object' && 'data-component' in props ? props['data-component'] : undefined;
const read = overviewService.runDetail as jest.Mock;
const tag = (flowId = 'run') =>
  `<AixUI component="workflow.WorkflowRunCard">${JSON.stringify({
    schemaVersion: 1,
    kind: 'workflow-run',
    workflowId: 'wf',
    flowId,
    user_id: 'forged-caller',
  })}</AixUI>`;
const message = (id: string, content: string, role = 'assistant', extra: Block[] = []) =>
  ({ id, role, content, blocks: [{ type: 'text', content }, ...extra] } as ChatMessage);
const projection = {
  run: mapOverviewDetailedRun({
    flow_id: 'run',
    workflow_id: 'wf',
    workflow_title: '真实工作流',
    status: 'succeeded',
    workflow_version: 3,
    total_duration_ms: 1250,
    node_count: 2,
  }),
  nodes: [
    mapOverviewNode({ flow_id: 'run', node_id: 'n1', attempt: 1, status: 'failed' }),
    mapOverviewNode({ flow_id: 'run', node_id: 'n1', attempt: 2, status: 'succeeded' }),
    mapOverviewNode({ flow_id: 'run', node_id: 'n2', attempt: 1, status: 'failed' }),
  ],
};
const getBlocks = (m: ChatMessage) => m.blocks ?? [];
function props(messages: ChatMessage[]) {
  return {
    messages,
    authenticatedUserId: 'signed-in-user',
    conversationKey: 'session',
    isRequesting: false,
    isLoadingMessages: false,
    interactions: {
      rootRef: { current: null },
      selection: null,
      unreadCount: 0,
      copyText: jest.fn(),
      markRead: jest.fn(),
    } as never,
    onStop: jest.fn(),
    onEditMessage: jest.fn(),
    onQuoteSelected: jest.fn(),
    onExplainSelected: jest.fn(),
    resolveSender: () => ({ name: 'Bot', avatar: null }),
    getMessageTime: () => undefined,
    getMessageBlocks: getBlocks,
    onOpenWorkflowRun: jest.fn(),
  };
}
beforeEach(() => {
  read.mockReset().mockResolvedValue(projection);
  mockTools = [];
  mockFiles = [];
});

test('real Bubble preserves Markdown/tool/file behavior and copy originals; deduplicates loaded references and opens exact frontend reference', async () => {
  const tool = { type: 'tool_execution', steps: [{ name: 'start_async', input: tag('tool') }] } as Block;
  const file = { type: 'file-card', resource_id: 'file', file_name: 'report.md' } as Block;
  const messages = [
    message('first', `**原有正文**\n\n${tag()}\n\n[文件引用](#file)`, 'assistant', [tool, file]),
    message('second', `重复正文\n\n${tag()}`),
    message('reference-only-repeat', tag()),
  ];
  const listProps = props(messages);
  const { container } = render(<ChatMessageList {...listProps} />);
  const card = await screen.findByRole('region', { name: '工作流运行卡片' });
  await waitFor(() => expect(within(card).getByText('真实工作流')).toBeInTheDocument());
  expect(container.querySelector('strong')?.textContent).toBe('原有正文');
  expect(screen.getByRole('link', { name: '文件引用' })).toHaveAttribute('href', '#file');
  expect(screen.getByText('重复正文')).toBeInTheDocument();
  expect(container.querySelector('[data-message-id="reference-only-repeat"]')).toBeNull();
  // The app-level layered tool view replaces the SDK renderer, so the SDK probe must not render.
  expect(within(screen.getByTestId('tool-steps-view')).getByText('已执行 1 步')).toBeInTheDocument();
  expect(screen.getByText('existing file')).toBeInTheDocument();
  expect(mockTools).toHaveLength(0);
  expect(mockFiles).toContain(file);
  expect(screen.getAllByRole('region', { name: '工作流运行卡片' })).toHaveLength(1);
  expect(read).toHaveBeenCalledWith('wf', 'run', { user_id: 'signed-in-user' }, expect.any(AbortSignal));
  expect(read).toHaveBeenCalledTimes(1);
  expect(within(card).getByText('1 成功 / 1 失败 / 2 总计')).toBeInTheDocument();
  expect(within(card).getByText('1.3s')).toBeInTheDocument();
  fireEvent.click(within(card).getByRole('button', { name: '查看详情' }));
  expect(listProps.onOpenWorkflowRun).toHaveBeenCalledWith({ workflowId: 'wf', runId: 'run' });
  fireEvent.click(screen.getAllByText('copy')[0]);
  expect((listProps.interactions as { copyText: jest.Mock }).copyText).toHaveBeenCalledWith(messages[0].content);
  expect(messages[0].blocks?.[0]).toEqual({ type: 'text', content: messages[0].content });
});

test.each(['think', 'thinking', 'fenced', 'streaming-think', 'streaming-thinking'])(
  'thinking never starts a read or consumes a later visible receipt: %s',
  async (kind) => {
    const hidden =
      kind === 'fenced'
        ? '```think\n' + tag() + '\n```'
        : kind.startsWith('streaming-')
        ? `<${kind.slice(10)}>${tag()}`
        : `<${kind}>${tag()}</${kind}>`;
    const messages = [message('reasoning', hidden)];
    const listProps = props(messages);
    const { container, rerender } = render(<ChatMessageList {...listProps} />);
    expect(screen.queryByRole('region', { name: '工作流运行卡片' })).not.toBeInTheDocument();
    expect(read).not.toHaveBeenCalled();
    rerender(
      <ChatMessageList
        {...listProps}
        messages={[...messages, message('visible', `<think>private</think>\n${tag()}`)]}
      />,
    );
    const card = await screen.findByRole('region', { name: '工作流运行卡片' });
    expect(container.querySelector('[data-message-id="visible"]')).toContainElement(card);
    await waitFor(() => expect(within(card).getByText('真实工作流')).toBeInTheDocument());
    expect(read).toHaveBeenCalledTimes(1);
  },
);

test('a duplicate-only receipt in SDK blocks has no row, but unrelated blocks and empty messages are preserved', async () => {
  const only = {
    ...message('sdk-only', ` \n${tag()}\n `, 'assistant', [{ type: 'text', content: '  ' } as Block]),
    content: '',
  };
  const withFile = {
    ...message('sdk-file', `${tag()}\n`, 'assistant', [{ type: 'file-card', file_name: 'report.md' } as Block]),
    content: '',
  };
  const { container } = render(
    <ChatMessageList {...props([message('original', tag()), only, withFile, message('empty', '')])} />,
  );
  await screen.findByText('真实工作流');
  expect(container.querySelector('[data-message-id="sdk-only"]')).toBeNull();
  expect(screen.getByText('existing file').closest('[data-message-id]')).toHaveAttribute('data-message-id', 'sdk-file');
  expect(container.querySelector('[data-message-id="empty"]')).not.toBeNull();
  expect(read).toHaveBeenCalledTimes(1);
});

test('user/code examples and incomplete or unknown schemas create no card and perform no service read', async () => {
  const messages = [
    message('user', tag(), 'user'),
    message('example', `\`${tag()}\`\n\n\`\`\`xml\n${tag()}\n\`\`\``),
    message('unknown', tag().replace('schemaVersion":1', 'schemaVersion":2')),
    message('partial', tag().slice(0, -8)),
  ];
  render(<ChatMessageList {...props(messages)} />);
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.queryByRole('region', { name: '工作流运行卡片' })).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

test('callback changes do not remount/refetch; separate runs render independently', async () => {
  const messages = [message('a', tag()), message('b', tag('run-2'))];
  const listProps = props(messages);
  const { rerender } = render(<ChatMessageList {...listProps} />);
  await waitFor(() => expect(screen.getAllByText('真实工作流')).toHaveLength(2));
  const changedCallback = jest.fn();
  rerender(<ChatMessageList {...listProps} onOpenWorkflowRun={changedCallback} />);
  fireEvent.click(screen.getAllByRole('button', { name: '查看详情' })[0]);
  expect(changedCallback).toHaveBeenCalledWith({ workflowId: 'wf', runId: 'run' });
  expect(read).toHaveBeenCalledTimes(2);
});

test('missing fields stay unknown and read failure offers retry without fixture fallback', async () => {
  read.mockRejectedValueOnce(new Error('真实服务不可用')).mockResolvedValue({
    run: mapOverviewDetailedRun({ flow_id: 'run', workflow_id: 'wf', status: 'running' }),
    nodes: [],
  });
  render(<ChatMessageList {...props([message('a', tag())])} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('真实服务不可用');
  expect(screen.queryByText('真实工作流')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '重试读取' }));
  expect(await screen.findByText('未知 成功 / 未知 失败 / 未知 总计')).toBeInTheDocument();
  expect(screen.getAllByText('接口未提供')).toHaveLength(2);
  expect(screen.getByText('运行中')).toBeInTheDocument();
});

test('serialized custom blocks cannot manufacture a workflow card outside the assistant text projection', async () => {
  const fake = { type: 'workflow-run-card', reference: { workflowId: 'forged', runId: 'forged' } } as Block;
  render(
    <ChatMessageList
      {...props([message('tool-json', '普通工具消息', 'assistant', [fake]), message('human-json', '', 'user', [fake])])}
    />,
  );
  await act(async () => {
    await Promise.resolve();
  });
  expect(screen.queryByRole('region', { name: '工作流运行卡片' })).toBeNull();
  expect(read).not.toHaveBeenCalled();
});

test('a valid reference between unmatched paragraph backticks still uses the local card', async () => {
  render(<ChatMessageList {...props([message('paragraphs', `\`unmatched\n\n${tag()}\n\n\`later`)])} />);
  const card = await screen.findByRole('region', { name: '工作流运行卡片' });
  await waitFor(() => expect(within(card).getByText('真实工作流')).toBeInTheDocument());
  expect(read).toHaveBeenCalledTimes(1);
});

test('SDK fallback cannot mount a reserved workflow component from multiline code; legacy UI is preserved', async () => {
  const sdkUi = jest.requireActual('@tc-chat/ui/es/MarkdownRender/plugins/components/AixUiComponent');
  const mounted = jest.spyOn(sdkUi, 'AixUiComponent').mockImplementation(() => <div>legacy SDK card</div>);
  try {
    const example = `\`first line\n${tag('example')}\nlast line\``;
    const legacy = '<AixUI component="legacy.NodeResult">{}</AixUI>';
    const { container } = render(<ChatMessageList {...props([message('code', `${example}\n\n${legacy}`)])} />);
    await screen.findByText('legacy SDK card');
    await waitFor(() => expect(container.textContent).toContain(tag('example')));
    expect(mounted.mock.calls.filter(([p]) => sdkComponent(p) === 'workflow.WorkflowRunCard')).toHaveLength(0);
    expect(mounted.mock.calls.some(([p]) => sdkComponent(p) === 'legacy.NodeResult')).toBe(true);
    expect(screen.queryByRole('region', { name: '工作流运行卡片' })).toBeNull();
    expect(read).not.toHaveBeenCalled();
  } finally {
    mounted.mockRestore();
  }
});

test.each([
  {
    nodeCount: null,
    succeededCount: null,
    failedCount: null,
    nodes: [],
    now: null,
    text: '未知 成功 / 未知 失败 / 未知 总计',
  },
  {
    nodeCount: null,
    succeededCount: 8,
    failedCount: 9,
    nodes: projection.nodes,
    now: null,
    text: '1 成功 / 1 失败 / 未知 总计',
  },
  { nodeCount: 2, succeededCount: 2, failedCount: 0, nodes: [], now: '2', text: '2 成功 / 0 失败 / 2 总计' },
  {
    nodeCount: 1,
    succeededCount: 8,
    failedCount: 9,
    nodes: projection.nodes,
    now: '2',
    text: '1 成功 / 1 失败 / 2 总计',
  },
  { nodeCount: 0, succeededCount: 0, failedCount: 0, nodes: [], now: '0', text: '0 成功 / 0 失败 / 0 总计' },
  {
    nodeCount: 3,
    succeededCount: null,
    failedCount: null,
    nodes: [],
    now: null,
    text: '未知 成功 / 未知 失败 / 3 总计',
  },
])('card and formal summary share count evidence: $text', async ({ nodes, text, now, ...counts }) => {
  const run = { ...projection.run, ...counts };
  read.mockResolvedValue({ run, nodes });
  render(
    <>
      <ChatMessageList {...props([message('counts', tag())])} />
      <RunSummaryHeader run={run} nodes={nodes} onRefresh={jest.fn()} />
    </>,
  );
  const card = await screen.findByRole('region', { name: '工作流运行卡片' });
  await waitFor(() => expect(within(card).getByText(text)).toBeInTheDocument());
  const formal = screen.getByRole('region', { name: '运行摘要' });
  expect(within(formal).getByText(text)).toBeInTheDocument();
  const progress = within(formal).getByRole('progressbar');
  expect(progress.getAttribute('aria-valuenow')).toBe(now);
});

test.each([
  tag(),
  tag().replace('schemaVersion":1', 'schemaVersion":2'),
  tag().slice(0, -8),
  '<AixUI component="workflow.WorkflowRunCard" />',
])(
  'an unprojected reserved tag is literal in SDK fallback, while legacy components still mount (%#)',
  async (reserved) => {
    const sdkUi = jest.requireActual('@tc-chat/ui/es/MarkdownRender/plugins/components/AixUiComponent');
    const mounted = jest.spyOn(sdkUi, 'AixUiComponent').mockImplementation(() => <div>legacy SDK card</div>);
    try {
      const legacy = '<AixUI component="legacy.NodeResult">{}</AixUI>';
      const { container } = render(
        <>
          <MarkdownRenderer content={reserved} extensions={[workflowRunAixUiPlugin]} />
          <MarkdownRenderer content={legacy} extensions={[workflowRunAixUiPlugin]} />
        </>,
      );
      await screen.findByText('legacy SDK card');
      await waitFor(() => expect(container.textContent).toContain(reserved));
      expect(mounted.mock.calls.filter(([p]) => sdkComponent(p) === 'workflow.WorkflowRunCard')).toHaveLength(0);
      expect(mounted.mock.calls.some(([p]) => sdkComponent(p) === 'legacy.NodeResult')).toBe(true);
      expect(read).not.toHaveBeenCalled();
    } finally {
      mounted.mockRestore();
    }
  },
);
