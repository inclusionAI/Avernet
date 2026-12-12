/** @jest-environment jsdom */
/**
 * The read-only document a reference shows says where it came from.
 *
 * A definition reference and a Bot reference are both read-only, and they are
 * not the same thing: one is a stored template edited in 我的 Agent 库, the other
 * is a running Bot's configuration exported at submit. The copy used to say
 * 来自定义库 for both.
 */
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

import { ManifestField } from '@/components/agentswarm/ManifestField';
import { createAgentDraft } from '@/domain/agentswarm/draft';

// The read-only YAML panel renders through the highlighted CodeMirror editor,
// whose lazy import cannot run under jsdom. Stub it with a plain <pre>: these
// cases assert the document text and the copy around it, not highlighting.
jest.mock('@/pages/Workspace/components/Modals/YamlEditor', () => ({
  YamlCodeEditor: ({ value }: { value: string }) => (
    <pre data-testid="yaml-editor-stub">{value}</pre>
  ),
}));

const renderField = (source: 'definition' | 'bot') =>
  render(
    <ManifestField
      agent={createAgentDraft({ name: 'a', role: 'r', kind: 'bot' })}
      synthesized={false}
      readOnly
      source={source}
      onChange={() => {}}
    />,
  );

test('a bot-sourced document names its Bot', () => {
  renderField('bot');
  expect(
    screen.getByText(
      '来自我的 Bot，只读。该 Bot 的配置在提交时导出并快照到本次运行，要改行为请修改该 Bot。',
    ),
  ).toBeInTheDocument();
});

test('a definition-sourced document names 我的 Agent 库', () => {
  renderField('definition');
  expect(
    screen.getByText(
      '来自我的 Agent 库，只读。要修改请到「我的 Agent 库」编辑该定义，或改名为新名称另存一份。',
    ),
  ).toBeInTheDocument();
});

test('neither read-only note says the old 来自定义库 wording', () => {
  for (const source of ['bot', 'definition'] as const) {
    const { unmount } = renderField(source);
    expect(screen.queryByText(/来自定义库/)).not.toBeInTheDocument();
    unmount();
  }
});