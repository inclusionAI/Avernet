/** @jest-environment jsdom */
/**
 * What a 我的 Bot entry lets you edit.
 *
 * Name and role describe this run's agent. Instructions, identity, capabilities
 * and model are the Bot's own: they become part of its exported document at
 * submit, so an editable field here would promise a change the submit ignores.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

import { AgentEditor } from '@/components/agentswarm/AgentFieldCard';
import { RosterSection } from '@/components/agentswarm/RosterSection';
import { createBotSourceRef, createNewAgentRef, toSubmitDTO } from '@/domain/agentswarm/draft';

// The read-only YAML panel renders through the highlighted CodeMirror editor,
// whose lazy import cannot run under jsdom. Stub it with a plain <pre>: these
// cases assert the document text and the copy around it, not highlighting.
jest.mock('@/pages/Workspace/components/Modals/YamlEditor', () => ({
  YamlCodeEditor: ({ value }: { value: string }) => (
    <pre data-testid="yaml-editor-stub">{value}</pre>
  ),
}));

const botRef = () =>
  createBotSourceRef({
    realBotId: 'bot_1',
    botId: 'bot_1',
    displayName: '空间助手',
    ownerId: 'u1',
  });

/** The card at a chosen tab: `Tabs` is controlled, so a click does not switch it. */
const editor = ({ ref = botRef(), tab = 'basic' as 'basic' | 'capabilities' } = {}) => (
  <AgentEditor
    refs={[ref]}
    index={0}
    tab={tab}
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
  />
);

const renderEditor = (ref = botRef()) => render(editor({ ref }));


test('a 我的 Bot entry keeps its name editable', () => {
  renderEditor();
  const name = screen.getByLabelText(/名称|name/i) as HTMLInputElement;
  expect(name).not.toBeDisabled();
});

test('a 我的 Bot entry keeps its role editable', () => {
  renderEditor();
  const role = screen.getByLabelText(/角色|职责|role/i) as HTMLTextAreaElement;
  expect(role).not.toBeDisabled();
});

test('instructions are the Bot\'s, so they are read-only here', () => {
  renderEditor();
  const instructions = screen.getByLabelText(/指令/) as HTMLTextAreaElement;
  expect(instructions).toBeDisabled();
  expect(
    screen.getByText('指令来源所选 Bot，这里只读。要改行为请修改该 Bot，或换一个 Bot。'),
  ).toBeInTheDocument();
});

test('the manifest is read-only for a 我的 Bot entry', async () => {
  renderEditor();
  fireEvent.click(screen.getByRole('tab', { name: '身份与能力' }));
  // The manifest editor exposes no textarea to edit in this mode.
  expect(screen.queryByRole('textbox', { name: /YAML|清单/i })).not.toBeInTheDocument();
});

test('a new entry still edits its instructions', () => {
  // The read-only rule is about bot entries only; a fresh agent writes its own.
  renderEditor(createNewAgentRef({ name: 'planner', role: 'plans', kind: 'llm' }));
  expect(screen.getByLabelText(/指令/)).not.toBeDisabled();
});
test('a bot entry is labelled 来自我的 Bot, not 来自我的 Agent 库', () => {
  // The banner names the source; the capabilities tab's document is read-only
  // too and used to reuse the definition wording for it.
  renderEditor();
  expect(screen.getByText(/来自我的 Bot：/)).toBeInTheDocument();
  expect(screen.queryByText(/来自我的 Agent 库：/)).not.toBeInTheDocument();
});

test('the card does not surface a separate 执行身份 block', () => {
  // Running as its own source Bot is the default behavior, not a setting: the
  // card shows the source Bot and stops there.
  render(editor({ tab: 'capabilities' }));
  expect(screen.queryByText('执行身份')).not.toBeInTheDocument();
  expect(screen.queryByText(/的身份运行/)).not.toBeInTheDocument();
});

test('renaming a bot entry changes the catalog name it submits', () => {
  // The name field writes body.name, but the submit sends `alias`. With only
  // body.name updated, the run was catalogued under the source Bot's name and
  // the operator's rename silently vanished.
  const onChange = jest.fn();
  render(
    <RosterSection
      draft={{ goal: 'g', refs: [botRef()], identityBotId: undefined }}
      onChange={onChange}
      showFieldErrors={false}
      duplicateNames={new Set()}
      issueFor={() => undefined}
      definitions={[]}
    />,
  );
  fireEvent.change(screen.getByLabelText(/名称/), { target: { value: 'general' } });
  const next = onChange.mock.calls[0][0];
  expect(next.refs[0].alias).toBe('general');
  expect(next.refs[0].body.name).toBe('general');
  // And the submit that follows uses it.
  expect(toSubmitDTO(next, 'teamclaw').bot_refs?.[0].alias).toBe('general');
});
