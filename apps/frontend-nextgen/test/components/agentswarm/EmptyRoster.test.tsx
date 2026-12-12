/** @jest-environment jsdom */
/**
 * An empty roster is a legal form state, not a trap.
 *
 * Removing the last agent used to be blocked, which made a wrong Bot pick
 * irreversible without first adding a second agent. Removal is now always
 * allowed; the submit is what refuses an empty roster, and its label says so.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';

import { AgentEditor, type AgentTab } from '@/components/agentswarm/AgentFieldCard';
import { ComputeConfigForm } from '@/components/agentswarm/ComputeConfigForm';
import {
  createBotSourceRef,
  type AgentRefDraft,
  type ComputeDraft,
} from '@/domain/agentswarm/draft';

const botRef = (): AgentRefDraft =>
  createBotSourceRef({
    realBotId: 'bot_1',
    botId: 'bot_1',
    displayName: '助手',
    ownerId: 'u1',
  });

test('the last agent can be removed, leaving an empty roster', () => {
  const refs = [botRef()];
  let after: AgentRefDraft[] | null = null;
  render(
    <AgentEditor
      refs={refs}
      index={0}
      tab={'basic' as AgentTab}
      onTabChange={() => {}}
      onSelect={() => {}}
      showErrors={false}
      duplicateNames={new Set()}
      canRemove
      onChange={() => {}}
      onDuplicate={() => {}}
      onRemove={() => {
        after = refs.filter((_, i) => i !== 0);
      }}
      onAdd={() => {}}
      tenant="teamclaw"
    />,
  );
  const remove = screen.getByRole('button', { name: '移除' });
  expect(remove).toBeEnabled();
  fireEvent.click(remove);
  expect(after).toEqual([]);
});

test('an empty roster renders a prompt instead of crashing', () => {
  render(
    <AgentEditor
      refs={[]}
      index={0}
      tab={'basic' as AgentTab}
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
  expect(screen.getByText('还没有执行 Agent')).toBeInTheDocument();
  // The shortcut is labelled after what it does; the source menu above it is
  // the 添加 Agent control, so this one must not read the same.
  expect(screen.getByRole('button', { name: /空白创建/ })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /添加 Agent/ })).toBeNull();
});

const draft = (refs: AgentRefDraft[]): ComputeDraft => ({
  goal: '做一个任务',
  refs,
  identityBotId: 'identity',
});

function FormHarness({ initial }: { initial: ComputeDraft }) {
  const [d, setD] = useState(initial);
  return (
    <ComputeConfigForm
      draft={d}
      onChange={setD}
      tenant="teamclaw"
      submitting={false}
      onSubmit={() => {
        (window as unknown as { __submitted?: boolean }).__submitted = true;
      }}
      identityOptions={[]}
    />
  );
}

test('an empty roster is not submitted, and the button says why', () => {
  (window as unknown as { __submitted?: boolean }).__submitted = false;
  render(<FormHarness initial={draft([])} />);

  const submit = screen.getByRole('button', { name: '请先添加 Agent' });
  fireEvent.click(submit);
  expect((window as unknown as { __submitted?: boolean }).__submitted).toBe(false);
});

test('a roster with an agent offers the normal submit', () => {
  render(<FormHarness initial={draft([botRef()])} />);
  expect(screen.getByRole('button', { name: '提交计算任务' })).toBeInTheDocument();
});