/** @jest-environment jsdom */
// 单聊与协作群聊的消息气泡都必须挂上 codeBlockPlugin，且排在预置扩展之后
// （组件映射按扩展顺序合并，最后一个注册的 code 生效）。
import { ChatMessageList } from '@/components/Workspace/ChatPanel/ChatMessageList';
import { GroupChatBubble } from '@/pages/Workspace/components/GroupChatPane/GroupChatBubble';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom/jest-globals';
import type { ReactNode } from 'react';
import { render } from '@testing-library/react';

// 模拟工厂只能引用 mock 前缀命名的外部变量，因此收集器命名为 mockBubble。
const mockBubble = jest.fn(() => null);
jest.mock('@tc-chat/ui/es/Bubble', () => ({ Bubble: (props: unknown) => mockBubble(props) }));
// 工厂内不能引用文件顶部导入的 React 对象，须在工厂内 require。
jest.mock('@tc-chat/ui/es/ChatLayout', () => {
  const React = require('react');
  return {
    ChatLayout: {
      List: ({ renderItem, messages }: { renderItem: (message: unknown, index: number) => unknown; messages: unknown[] }) =>
        React.createElement(
          React.Fragment,
          null,
          ...messages.map((message, index) =>
            React.createElement(React.Fragment, { key: index }, renderItem(message, index) as ReactNode),
          ),
        ),
    },
  };
});
jest.mock('@tc-chat/ui/es/MarkdownRender', () => ({
  aixUiPlugin: { name: 'aixui' },
  fileRefPlugin: { name: 'fileRef' },
  SystemNotice: () => null,
}));

// 入参是气泡组件收到的完整属性，扩展列表挂在 markdown 下。
const extensionNames = (props: { markdown?: { extensions?: { name: string }[] } } | undefined) =>
  (props?.markdown?.extensions ?? []).map((extension) => extension.name);

describe('code block plugin wiring', () => {
  it('is appended after the preset extensions in the single-chat bubble', () => {
    const code = '```ts\nconst a = 1\n```';
    render(
      <ChatMessageList
        messages={[{ id: 'm1', role: 'assistant', content: code, status: 'done' }] as never}
        isRequesting={false}
        isLoadingMessages={false}
        interactions={{ rootRef: { current: null } } as never}
        onStop={() => undefined}
        onEditMessage={() => undefined}
        onQuoteSelected={() => undefined}
        onExplainSelected={() => undefined}
        resolveSender={() => ({ name: 'Bot', avatar: null })}
        getMessageTime={() => undefined}
        getMessageBlocks={() => [{ type: 'text', content: code }] as never}
      />,
    );
    expect(extensionNames(mockBubble.mock.calls.at(-1)?.[0] as never)).toEqual(['aixui', 'fileRef', 'code-block', 'tool-steps']);
  });

  it('is appended after the preset extensions in the group-chat bubble', () => {
    render(
      <GroupChatBubble
        message={{ id: 'a', role: 'assistant', content: 'ok', status: 'done' }}
        isLastMessage
        isRequesting={false}
        group={{ participants: [] } as never}
        participants={[]}
      />,
    );
    expect(extensionNames(mockBubble.mock.calls.at(-1)?.[0] as never)).toEqual(['aixui', 'fileRef', 'code-block', 'tool-steps']);
  });
});
