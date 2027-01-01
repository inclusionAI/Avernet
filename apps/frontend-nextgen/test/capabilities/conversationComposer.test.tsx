/** @jest-environment jsdom */
import { defaultCapabilities, extendCapabilities } from '@/capabilities';
import type { ConversationComposerProps } from '@/capabilities/conversationComposer';
import { ConversationComposerHost } from '@/components/Workspace/ConversationComposerHost';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import { useState } from 'react';
const bot = { realBotId: 'b', botId: 'b:owner', ownerId: 'owner', botType: 'personal' } as ChatBotView;
const desktop = { ...bot, botType: 'desktop', engineOwnerId: 'engine-owner', spaceId: 'space', isFriendBot: false };
const session = { sessionId: 's', botId: bot.botId } as BotChatSessionView;
const send = jest.fn();
afterEach(() => extendCapabilities({ getConversationComposer: defaultCapabilities.getConversationComposer }));
it('public default passes commands and sending through without an extension', () => {
  const command = { categories: [] };
  const child = jest.fn((value) => (
    <button type="button" onClick={() => value.onSend('original')}>
      send
    </button>
  ));
  render(
    <ConversationComposerHost bot={bot} session={session} command={command} onSend={send}>
      {child}
    </ConversationComposerHost>,
  );
  expect(child.mock.calls[0][0]).toEqual({ command, onSend: send });
});
it('keys extension state by bot, owner, session and runtime context', () => {
  function Extension({ children, context, ...value }: ConversationComposerProps) {
    const [initial] = useState(context.sessionId);
    return (
      <>
        {children(value)}
        <span>
          {context.botId}/{context.ownerId}/{initial}
        </span>
      </>
    );
  }
  extendCapabilities({ getConversationComposer: () => ({ status: 'available', value: Extension }) });
  const child = () => <span>normal input</span>;
  const { rerender } = render(
    <ConversationComposerHost bot={bot} session={session} onSend={send}>
      {child}
    </ConversationComposerHost>,
  );
  expect(screen.getByText('b/owner/s')).toBeVisible();
  rerender(
    <ConversationComposerHost
      bot={{ ...bot, ownerId: 'other' }}
      session={{ ...session, sessionId: 'new' }}
      onSend={send}
    >
      {child}
    </ConversationComposerHost>,
  );
  expect(screen.getByText('b/other/new')).toBeVisible();
});
it('passes desktop context to the registered composer extension', () => {
  const Extension = jest.fn(({ context }: ConversationComposerProps) => <span>{context.botType} input</span>);
  extendCapabilities({ getConversationComposer: () => ({ status: 'available', value: Extension }) });
  render(
    <ConversationComposerHost bot={desktop} session={session} onSend={send}>
      {() => <span>normal input</span>}
    </ConversationComposerHost>,
  );
  expect(Extension).toHaveBeenCalled();
  expect(Extension.mock.calls[0][0].context).toEqual({
    botId: 'b',
    ownerId: 'owner',
    knowledgeOwnerId: 'engine-owner',
    sessionId: 's',
    spaceId: 'space',
    botType: 'desktop',
    isFriendBot: false,
    runtimeStage: 'draft',
  });
  expect(screen.getByText('desktop input')).toBeVisible();
});

it.each([
  { bot: null, session },
  { bot: { ...bot, ownerId: undefined }, session },
  { bot: { ...desktop, realBotId: '' }, session },
  { bot: desktop, session: null },
])(
  'keeps the original input without a bot identity or session: %j',
  ({ bot: target, session: targetSession }) => {
    const Extension = jest.fn(() => <span>extension</span>);
    extendCapabilities({ getConversationComposer: () => ({ status: 'available', value: Extension }) });
    render(
      <ConversationComposerHost bot={target} session={targetSession} onSend={send}>
        {() => <span>normal input</span>}
      </ConversationComposerHost>,
    );
    expect(Extension).not.toHaveBeenCalled();
    expect(screen.getByText('normal input')).toBeVisible();
  },
);

it('keeps team chat entity addressing separate from the actual knowledge Owner', () => {
  let observed: ConversationComposerProps['context'] | undefined;
  function Extension({ context, children, ...value }: ConversationComposerProps) {
    observed = context;
    return children(value);
  }
  extendCapabilities({ getConversationComposer: () => ({ status: 'available', value: Extension }) });
  render(
    <ConversationComposerHost
      bot={{ ...bot, botType: 'service', isTeamBot: true, ownerId: 'team-entity', engineOwnerId: 'actual-owner' }}
      session={session}
      onSend={send}
    >
      {() => <span>normal input</span>}
    </ConversationComposerHost>,
  );
  expect(observed?.ownerId).toBe('team-entity');
  expect(observed?.knowledgeOwnerId).toBe('actual-owner');
  expect(screen.getByText('normal input')).toBeVisible();
});

it('does not guess a team knowledge Owner from the native chat entity', () => {
  const Extension = jest.fn(() => <span>extension</span>);
  extendCapabilities({ getConversationComposer: () => ({ status: 'available', value: Extension }) });
  render(
    <ConversationComposerHost
      bot={{ ...bot, botType: 'service', isTeamBot: true, ownerId: 'team-entity' }}
      session={session}
      onSend={send}
    >
      {() => <span>normal input</span>}
    </ConversationComposerHost>,
  );
  expect(Extension).not.toHaveBeenCalled();
  expect(screen.getByText('normal input')).toBeVisible();
});
