/** @jest-environment jsdom */
/**
 * The export is taken when a Bot is selected, and carried into the roster.
 *
 * The browser showed the card's own fetch never firing; the fetch now happens in
 * the picker at selection time, so the entry arrives already holding the
 * document and the panel renders it without issuing any request.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { DefinitionPicker } from '@/components/agentswarm/DefinitionPicker';
import { AgentEditor, type AgentTab } from '@/components/agentswarm/AgentFieldCard';
import { createBotSourceRef } from '@/domain/agentswarm/draft';
import type { ChatBotView } from '@/services/workspace/botSessionService';

// The read-only YAML panel renders through the highlighted CodeMirror editor,
// whose lazy import cannot run under jsdom. Stub it with a plain <pre>: these
// cases assert the document text and the copy around it, not highlighting.
jest.mock('@/pages/Workspace/components/Modals/YamlEditor', () => ({
  YamlCodeEditor: ({ value }: { value: string }) => (
    <pre data-testid="yaml-editor-stub">{value}</pre>
  ),
}));

const bot = (id: string, name: string, description?: string): ChatBotView =>
  ({
    botId: id,
    realBotId: id,
    ownerId: 'u1',
    displayName: name,
    description,
    status: 'ACTIVE',
    engine: 'openclaw',
    online: true,
    chatable: true,
  }) as ChatBotView;

const mockExportBotManifest = jest.fn();
jest.mock('@/services/agentswarm/service', () => ({
  exportBotManifest: (...args: unknown[]) => mockExportBotManifest(...args),
}));
jest.mock('@/hooks/useSpaceBots', () => ({
  useSpaceBots: () => ({
    bots: [
        bot('bot_1', '助手一') as ChatBotView,
        bot('bot_2', '助手二', '负责竞品动态调研') as ChatBotView,
      ],
    loading: false,
    error: null,
    reload: () => {},
  }),
  isSelectableSpaceBot: () => true,
}));
jest.mock('@/hooks/useDefinitions', () => ({
  useDefinitions: () => ({ definitions: [], total: 0, loading: false, error: null }),
}));
jest.mock('@/stores/workspaceStore', () => ({
  useWorkspaceStore: (select: (s: { activeIdentityId: string }) => unknown) =>
    select({ activeIdentityId: 'u1' }),
}));

beforeEach(() => mockExportBotManifest.mockReset());
const Document = "schema_version: 1\nscript:\n  body: 'echo from picker'\n";

const renderSpacePicker = (onAdd: (refs: unknown[]) => void = () => {}) =>
  render(
    <DefinitionPicker
      tenant="teamclaw"
      open
      initialSource="space"
      onOpenChange={() => {}}
      onAdd={onAdd as never}
    />,
  );

test('ticking a Bot fetches its export immediately, and the row says so', async () => {
  mockExportBotManifest.mockResolvedValue({ document: Document, warnings: [] });
  renderSpacePicker();

  fireEvent.click(screen.getByRole('checkbox', { name: /选择我的 Bot 助手一/ }));
  expect(mockExportBotManifest).toHaveBeenCalledWith('teamclaw', 'bot_1');

  await waitFor(() => expect(screen.getByText('已获取配置')).toBeInTheDocument());
});

test('the added entry carries the fetched document and its warnings', async () => {
  mockExportBotManifest.mockResolvedValue({
    document: Document,
    warnings: ['MCP servers are not exported'],
  });
  const added: { sourceDocument?: string; sourceDocumentWarnings?: string[] }[] = [];
  renderSpacePicker((refs) => {
    added.push(
      ...(refs as { sourceDocument?: string; sourceDocumentWarnings?: string[] }[]),
    );
  });

  fireEvent.click(screen.getByRole('checkbox', { name: /选择我的 Bot 助手一/ }));
  await waitFor(() => expect(screen.getByText('已获取配置')).toBeInTheDocument());
  fireEvent.click(screen.getByRole('button', { name: /^添加/ }));

  expect(added).toHaveLength(1);
  expect(added[0].sourceDocument).toBe(Document);
  expect(added[0].sourceDocumentWarnings).toEqual(['MCP servers are not exported']);
});

test('an export that failed blocks the add and says why', async () => {
  mockExportBotManifest.mockRejectedValue(new Error('HTTP 409'));
  renderSpacePicker();

  fireEvent.click(screen.getByRole('checkbox', { name: /选择我的 Bot 助手一/ }));
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('配置无法导出：HTTP 409'));
  expect(screen.getByRole('button', { name: /^添加/ })).toBeDisabled();
});

test('an entry with an embedded document renders it without fetching', async () => {
  mockExportBotManifest.mockResolvedValue({ document: Document, warnings: [] });
  const ref = createBotSourceRef(
    { realBotId: 'bot_9', botId: 'bot_9', displayName: '已选 Bot', ownerId: 'u1' },
    { document: "schema_version: 1\nscript:\n  body: 'echo embedded'\n", warnings: [] },
  );
  render(
    <AgentEditor
      refs={[ref]}
      index={0}
      tab={'capabilities' as AgentTab}
      onTabChange={() => {}}
      onSelect={() => {}}
      showErrors={false}
      duplicateNames={new Set()}
      canRemove
      onChange={() => {}}
      onDuplicate={() => {}}
      onRemove={() => {}}
      onAdd={() => {}}
      tenant="teamclaw"
    />,
  );

  await waitFor(() => expect(screen.getByText(/echo embedded/)).toBeInTheDocument());
  expect(screen.queryByText('正在导出该 Bot 的配置…')).not.toBeInTheDocument();
  // The panel never called out: the entry carried the document.
  expect(mockExportBotManifest).not.toHaveBeenCalled();
});
test('the role seeds from the description, and the name is the fallback', () => {
  const described = createBotSourceRef({
    realBotId: 'bot_a',
    botId: 'bot_a',
    displayName: '调研助手',
    description: '负责竞品动态调研',
    ownerId: 'u1',
  });
  expect(described.body.role).toBe('负责竞品动态调研');

  const bare = createBotSourceRef({
    realBotId: 'bot_b',
    botId: 'bot_b',
    displayName: 'default',
    description: '',
    ownerId: 'u1',
  });
  // The account's lone Bot is literally named `default` with no description;
  // the fallback is its name, bare — no wrapper text.
  expect(bare.body.role).toBe('default');
});

test('the blocked 添加 explains itself through a tooltip, not a title attribute', async () => {
  // A disabled button takes no hover, so the reason hangs off a span wrapper.
  // Before it was a `title`, which the public frontend gate rejects (TC-G006)
  // and which touch users never see.
  mockExportBotManifest.mockRejectedValue(new Error('HTTP 409'));
  renderSpacePicker();

  fireEvent.click(screen.getByRole('checkbox', { name: /选择我的 Bot 助手一/ }));
  const add = await screen.findByRole('button', { name: /^添加/ });
  await waitFor(() => expect(add).toBeDisabled());
  expect(add).not.toHaveAttribute('title');

  const user = userEvent.setup({ pointerEventsCheck: 0 });
  await user.hover(add.parentElement as HTMLElement);
  const bubble = await screen.findByRole('tooltip');
  expect(bubble).toHaveTextContent('所勾选 Bot 的配置尚未导出成功，不能添加');
});
