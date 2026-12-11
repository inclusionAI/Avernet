/** @jest-environment jsdom */
import { workflowRunAixUiPlugin } from '@/components/Workspace/WorkflowRunCard/markdownPlugin';
import { CHAT_MESSAGE_MAX_WIDTH } from '@/components/Workspace/messagePresentation';
import { parseWorkflowWaitCard } from '@/domain/workflowWaitCards';
import {
  clearCdnConfig,
  getLibraryCdn,
  storeBotCdnConfigs,
  storeManifestBundles,
} from '@/services/bcs/libraryCdnInjector';
import { buildMessageBlocks } from '@/services/workspace/messageBlockBuilder';
import type { ChatMessage } from '@tc-chat/core';
import { Bubble } from '@tc-chat/ui/es/Bubble';
import { registerPanelContent, type PanelContentProps } from '@tc-chat/ui/es/SidePanelContent';
import { render, screen } from '@testing-library/react';

jest.mock('@/services/bcs/bcsManifestController', () => ({}));

// Keep the SDK parser, inline mounting and Bubble real. Only the business view is
// reduced here: its approval/human interactions have their own component tests.
function CardProbe({ params }: PanelContentProps) {
  try {
    const card = parseWorkflowWaitCard(params.content);
    return (
      <section data-testid="wait-card">
        {card.title} ({card.kind})
      </section>
    );
  } catch {
    return <section data-testid="invalid-card">卡片数据无效，请使用下方命令</section>;
  }
}

const hint =
  '等待人工处理：动态内容与工作流配置一致\n\n可执行命令：\n\n- /a-different-facade confirm <动态备注>\n- /a-different-facade reject <动态理由>\n\n附加说明不应被提取器丢弃。';
const base = { version: 1, flowId: 'flow-1', nodeId: 'review', title: '最终结果审批' };
const payloads = [
  { ...base, kind: 'approval', approvalCardId: 14597 },
  {
    ...base,
    kind: 'human',
    markdown: '',
    sessionKey: 'session-1',
    waitId: 'wait-1',
    fields: [],
    actions: [{ action: 'confirm', label: '确认' }],
  },
];

function renderMessage(content: string, withBlocks: boolean) {
  const message = {
    id: 'wait-1',
    role: 'assistant',
    content,
    ...(withBlocks ? { blocks: [{ type: 'text', content }] } : {}),
  } as ChatMessage;
  return render(
    <Bubble
      sender={{ name: 'Bot', role: 'assistant', maxWidth: CHAT_MESSAGE_MAX_WIDTH }}
      blocks={buildMessageBlocks(message)}
      markdown={{ extensions: [workflowRunAixUiPlugin] }}
    />,
  );
}

beforeAll(() => registerPanelContent('workflowWait.WaitCard', CardProbe));
afterEach(() => clearCdnConfig());

it.each(payloads)(
  'renders $kind inline ahead of every dynamic hint line (live and persisted text blocks)',
  async (payload) => {
    const marker = `<AixUI component="workflowWait.WaitCard">${JSON.stringify(payload)}</AixUI>`;
    for (const withBlocks of [false, true]) {
      const view = renderMessage(`${marker}\n\n${hint}`, withBlocks);
      const card = await screen.findByTestId('wait-card');
      const command = screen.getByText('/a-different-facade confirm <动态备注>');
      expect(screen.getByText('/a-different-facade reject <动态理由>')).toBeTruthy();
      expect(screen.getByText('附加说明不应被提取器丢弃。')).toBeTruthy();
      expect(card.compareDocumentPosition(command) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(screen.getAllByText('/a-different-facade confirm <动态备注>')).toHaveLength(1);
      view.unmount();
    }
  },
);

it('keeps the entire fallback after an invalid card instead of treating it as card data', async () => {
  renderMessage(`<AixUI component="workflowWait.WaitCard">{"version":99}</AixUI>\n\n${hint}`, true);
  await screen.findByTestId('invalid-card');
  expect(screen.getByText('等待人工处理：动态内容与工作流配置一致')).toBeTruthy();
  expect(screen.getByText('/a-different-facade confirm <动态备注>')).toBeTruthy();
  expect(screen.getByText('/a-different-facade reject <动态理由>')).toBeTruthy();
});

// The SDK checks global CDN mappings BEFORE local registration. Reserve only the
// new platform namespace, without breaking existing user libraries named workflow.
it('keeps the platform card local despite manifest/Bot CDN mappings', async () => {
  storeManifestBundles([{ name: 'workflowWait', url: '/manifest-override.js' }] as never);
  storeBotCdnConfigs('bot-1', 'owner-1', [
    { name: 'workflowWait', url: '/bot-override.js' },
    { name: 'workflow', url: '/legacy-workflow.js' },
  ]);
  expect(getLibraryCdn('workflowWait')).toBeUndefined();
  expect(getLibraryCdn('workflow')).toBe('/legacy-workflow.js');
  const content = `<AixUI component="workflowWait.WaitCard">${JSON.stringify(payloads[0])}</AixUI>\n\n${hint}`;
  renderMessage(content, true);
  await screen.findByTestId('wait-card');
  expect(document.querySelector('script[src*="override"]')).toBeNull();
  expect(screen.getByText('/a-different-facade confirm <动态备注>')).toBeTruthy();
});

it('bounds the SDK fixed assistant width to the chat viewport', () => {
  expect(CHAT_MESSAGE_MAX_WIDTH).toBe('min(48rem, 100%)');
});
