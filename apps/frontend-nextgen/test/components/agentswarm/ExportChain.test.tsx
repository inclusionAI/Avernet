/** @jest-environment jsdom */
/**
 * The whole export chain, end to end, with only the network faked.
 *
 * The component tests mock `exportBotManifest`; those pass while the real app
 * fetches nothing, so the suspect is the chain behind it: component → service →
 * botController → transport params. Mocking `fetch` alone leaves every real
 * module in the path and catches a failure anywhere in it.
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

// jsdom ships no fetch; install the mock directly rather than spying.
const fetchMock = jest.fn() as unknown as jest.Mock;
(globalThis as unknown as { fetch: unknown }).fetch = fetchMock;

beforeEach(() => {
  fetchMock.mockReset();
  (globalThis as { TEAMCLAW_OPENAPI_USER_ID?: string }).TEAMCLAW_OPENAPI_USER_ID = '49912';
});

afterEach(() => {
  delete (globalThis as { TEAMCLAW_OPENAPI_USER_ID?: string }).TEAMCLAW_OPENAPI_USER_ID;
});

const renderEditor = () => {
  const ref = createBotSourceRef({
    realBotId: '20261127_7gcbw6ho',
    botId: '20261127_7gcbw6ho',
    displayName: '助手',
    ownerId: '49912',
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

test('the card issues a real POST to the export endpoint', async () => {
  fetchMock.mockResolvedValue(
    ({ status: 200, ok: true, headers: { get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null) }, json: async () => ({ code: 200000, message: 'OK', data: { bot_id: '20261127_7gcbw6ho', document: "schema_version: 1\nscript:\n  body: 'echo real chain'\n", warnings: [] } }), text: async () => JSON.stringify({ code: 200000, message: 'OK', data: { bot_id: '20261127_7gcbw6ho', document: "schema_version: 1\nscript:\n  body: 'echo real chain'\n", warnings: [] } }) }),
  );

  renderEditor();

  await waitFor(() => {
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  const call = fetchMock.mock.calls[0];
  const [url] = call as unknown as [RequestInfo];
  expect(String(url)).toContain('/openapi/v1/bots/20261127_7gcbw6ho/config-manifest/export');
});

test('the exported document reaches the panel through the whole chain', async () => {
  fetchMock.mockResolvedValue(
    ({ status: 200, ok: true, headers: { get: (name: string) => (name.toLowerCase() === 'content-type' ? 'application/json' : null) }, json: async () => ({ code: 200000, message: 'OK', data: { bot_id: '20261127_7gcbw6ho', document: "schema_version: 1\nscript:\n  body: 'echo real chain'\n", warnings: [] } }), text: async () => JSON.stringify({ code: 200000, message: 'OK', data: { bot_id: '20261127_7gcbw6ho', document: "schema_version: 1\nscript:\n  body: 'echo real chain'\n", warnings: [] } }) }),
  );

  renderEditor();

  await waitFor(() => expect(screen.getByText(/echo real chain/)).toBeInTheDocument());
  expect(screen.queryByText('正在导出该 Bot 的配置…')).not.toBeInTheDocument();
});