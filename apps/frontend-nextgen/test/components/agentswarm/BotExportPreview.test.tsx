/** @jest-environment jsdom */
/**
 * The 能力配置 YAML of a bot entry shows the Bot's exported document.
 *
 * A bot entry carries no `config_manifest` of its own — the document is produced
 * when the run is submitted — so the panel must fetch the export itself. Before
 * this it rendered the synthesized persona placeholder, or sat on 正在导出…
 * forever when the fetch never ran.
 */
import '@testing-library/jest-dom';
import { render, screen, waitFor } from '@testing-library/react';

import { AgentEditor, type AgentTab } from '@/components/agentswarm/AgentFieldCard';
import { createBotSourceRef } from '@/domain/agentswarm/draft';

// The read-only YAML panel renders through the highlighted CodeMirror editor,
// whose lazy import cannot run under jsdom. Stub it with a plain <pre>: these
// cases assert the document text and the copy around it, not highlighting.
jest.mock('@/pages/Workspace/components/Modals/YamlEditor', () => ({
  YamlCodeEditor: ({ value }: { value: string }) => (
    <pre data-testid="yaml-editor-stub">{value}</pre>
  ),
}));

const DOCUMENT = "schema_version: 1\nscript:\n  body: 'echo exported'\n";
const mockExportBotManifest = jest.fn();
jest.mock('@/services/agentswarm/service', () => ({
  exportBotManifest: (...args: unknown[]) => mockExportBotManifest(...args),
  validateIdentitySource: () => null,
}));

const renderEditor = () => {
  const ref = createBotSourceRef({
    realBotId: 'bot_1',
    botId: 'bot_1',
    displayName: '助手',
    ownerId: 'u1',
  });
  return render(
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
};

beforeEach(() => {
  mockExportBotManifest.mockReset();
});

test('the export is requested with the tenant and the source Bot', async () => {
  mockExportBotManifest.mockResolvedValue({ document: DOCUMENT, warnings: [] });
  renderEditor();
  await waitFor(() => expect(mockExportBotManifest).toHaveBeenCalledWith('teamclaw', 'bot_1'));
});

test('the exported document replaces the placeholder', async () => {
  mockExportBotManifest.mockResolvedValue({ document: DOCUMENT, warnings: [] });
  renderEditor();
  await waitFor(() => expect(screen.getByText(/echo exported/)).toBeInTheDocument());
  expect(screen.queryByText('正在导出该 Bot 的配置…')).not.toBeInTheDocument();
});

test('export warnings are carried but not displayed on this page', async () => {
  // The warnings are real facts about what will not transfer, but the Agent
  // Compute page does not render them — the document itself is the surface
  // there, and the raw backend strings fought the UI's language.
  mockExportBotManifest.mockResolvedValue({
    document: DOCUMENT,
    warnings: ['MCP servers are not exported'],
  });
  renderEditor();
  await waitFor(() => expect(screen.getByText(/echo exported/)).toBeInTheDocument());
  expect(screen.queryByText('MCP servers are not exported')).not.toBeInTheDocument();
});

test('a failed export says why instead of sitting on the placeholder', async () => {
  mockExportBotManifest.mockRejectedValue(new Error('HTTP 403'));
  renderEditor();
  await waitFor(() =>
    expect(screen.getByRole('alert')).toHaveTextContent('该 Bot 的配置无法导出：HTTP 403'),
  );
  // The placeholder is still there — there is no document — but the reason is
  // now visible beside it rather than being a silent wait.
  expect(screen.getByText('正在导出该 Bot 的配置…')).toBeInTheDocument();
});
test('a re-render does not cancel an in-flight export', async () => {
  // The card re-renders whenever the roster changes. If the effect's cleanup
  // cancels on every dependency change, the promise resolves into `cancelled`
  // and the panel stays on 正在导出… forever — which is what the running app
  // does. The fetch is held open here so the re-render lands mid-flight.
  let resolveExport: ((v: { document: string; warnings: string[] }) => void) | null = null;
  mockExportBotManifest.mockReturnValue(
    new Promise((resolve) => {
      resolveExport = resolve;
    }),
  );

  const ref = createBotSourceRef({
    realBotId: 'bot_1',
    botId: 'bot_1',
    displayName: '助手',
    ownerId: 'u1',
  });
  const renderWith = (role: string) =>
    <AgentEditor
      refs={[{ ...ref, body: { ...ref.body, role } }]}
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
    />;

  const { rerender } = render(renderWith('第一版角色'));
  // A second render with a different body: the export is still in flight.
  rerender(renderWith('第二版角色'));
  // The resolver is assigned inside the promise executor, which the flow
  // analysis cannot see; read it through the closure rather than a narrowing
  // it will not follow.
  const release = resolveExport as unknown as (v: {
    document: string;
    warnings: string[];
  }) => void;
  release({ document: DOCUMENT, warnings: [] });

  await waitFor(() => expect(screen.getByText(/echo exported/)).toBeInTheDocument());
});

test('tenant arriving after the first paint still starts the export', async () => {
  // The page resolves the tenant in a memo; an entry rendered before it lands
  // must fetch once it does, not sit on the placeholder.
  mockExportBotManifest.mockResolvedValue({ document: DOCUMENT, warnings: [] });
  const ref = createBotSourceRef({
    realBotId: 'bot_1',
    botId: 'bot_1',
    displayName: '助手',
    ownerId: 'u1',
  });
  const renderWith = (tenant?: string) =>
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
      tenant={tenant}
    />;

  const { rerender } = render(renderWith(undefined));
  expect(mockExportBotManifest).not.toHaveBeenCalled();

  rerender(renderWith('teamclaw'));
  await waitFor(() =>
    expect(mockExportBotManifest).toHaveBeenCalledWith('teamclaw', 'bot_1'),
  );
});
