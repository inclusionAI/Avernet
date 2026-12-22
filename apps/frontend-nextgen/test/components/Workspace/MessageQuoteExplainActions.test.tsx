/** @jest-environment jsdom */
// 消息下方常显的「引用 / 解释」入口：有圈选时把选中文字交给既有处理；无圈选时提示而不是静默无响应。
import { ChatMessageList } from '@/components/Workspace/ChatPanel/ChatMessageList';
import { MessageCopyAction } from '@/components/Workspace/MessageInteractionToolbar';
import { GroupChatBubble } from '@/pages/Workspace/components/GroupChatPane/GroupChatBubble';
import { readSelectionTextOrNotify } from '@/pages/Workspace/hooks/useMessageInteractions';
import { describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

const mockNotifyWarning = jest.fn();
jest.mock('@/components/ui', () => ({
  ...require('@jest/globals').jest.requireActual('@/components/ui'),
  notifyWarning: (message: string) => mockNotifyWarning(message),
}));

const mockBubble = jest.fn(() => null);
jest.mock('@tc-chat/ui/es/Bubble', () => ({ Bubble: (props: unknown) => mockBubble(props) }));
jest.mock('@tc-chat/ui/es/ChatLayout', () => {
  const React = require('react');
  return {
    ChatLayout: {
      List: ({
        renderItem,
        messages,
      }: {
        renderItem: (message: unknown, index: number) => unknown;
        messages: unknown[];
      }) =>
        React.createElement(
          React.Fragment,
          null,
          ...messages.map((message, index) =>
            React.createElement(React.Fragment, { key: index }, renderItem(message, index) as React.ReactNode),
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

describe('MessageCopyAction quote and explain entries', () => {
  it('renders both entries only when handlers are provided', () => {
    const { unmount } = render(<MessageCopyAction align="left" onQuote={jest.fn()} onExplain={jest.fn()} />);
    expect(screen.getByRole('button', { name: '引用选中文字' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '解释选中文字' })).toBeInTheDocument();
    unmount();

    render(<MessageCopyAction align="left" onCopy={jest.fn()} />);
    expect(screen.queryByRole('button', { name: '引用选中文字' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '解释选中文字' })).not.toBeInTheDocument();
  });

  it('keeps the text selection on press and invokes the handler on click', () => {
    const onQuote = jest.fn();
    const onExplain = jest.fn();
    render(<MessageCopyAction align="left" onQuote={onQuote} onExplain={onExplain} />);

    const quote = screen.getByRole('button', { name: '引用选中文字' });
    const press = new MouseEvent('mousedown', { bubbles: true, cancelable: true });
    quote.dispatchEvent(press);
    expect(press.defaultPrevented).toBe(true);

    fireEvent.click(quote);
    fireEvent.click(screen.getByRole('button', { name: '解释选中文字' }));
    expect(onQuote).toHaveBeenCalledTimes(1);
    expect(onExplain).toHaveBeenCalledTimes(1);
  });
});

describe('group-chat bubble wiring', () => {
  it('forwards quote and explain handlers to the actions under both human and bot messages', () => {
    const onQuote = jest.fn();
    const onExplain = jest.fn();
    for (const role of ['user', 'assistant'] as const) {
      const { unmount } = render(
        <GroupChatBubble
          message={{ id: `g-${role}`, role, content: 'hi', status: 'done' }}
          isLastMessage={false}
          isRequesting={false}
          group={{ participants: [] } as never}
          participants={[]}
          onCopy={jest.fn()}
          onQuote={onQuote}
          onExplain={onExplain}
        />,
      );
      fireEvent.click(screen.getByRole('button', { name: '引用选中文字' }));
      fireEvent.click(screen.getByRole('button', { name: '解释选中文字' }));
      unmount();
    }
    expect(onQuote).toHaveBeenCalledTimes(2);
    expect(onExplain).toHaveBeenCalledTimes(2);
  });
});

describe('readSelectionTextOrNotify', () => {
  it('returns the trimmed selection text', () => {
    expect(readSelectionTextOrNotify({ messageId: 'm1', text: '  hello  ', rect: {} as never }, '引用')).toBe('hello');
    expect(mockNotifyWarning).not.toHaveBeenCalled();
  });

  it('warns and returns null when nothing is selected', () => {
    expect(readSelectionTextOrNotify(null, '引用')).toBeNull();
    expect(readSelectionTextOrNotify({ messageId: 'm1', text: '   ', rect: {} as never }, '解释')).toBeNull();
    expect(mockNotifyWarning).toHaveBeenCalledWith('请先用光标圈选要引用的文字');
    expect(mockNotifyWarning).toHaveBeenCalledWith('请先用光标圈选要解释的文字');
  });
});

describe('single-chat wiring', () => {
  const renderList = (selection: { messageId: string; text: string; rect: DOMRect } | null) => {
    const onQuoteSelected = jest.fn();
    const onExplainSelected = jest.fn();
    render(
      <ChatMessageList
        messages={[{ id: 'm1', role: 'assistant', content: 'answer', status: 'done' }] as never}
        isRequesting={false}
        isLoadingMessages={false}
        interactions={{ rootRef: { current: null }, selection, copyText: jest.fn() } as never}
        onStop={() => undefined}
        onEditMessage={() => undefined}
        onQuoteSelected={onQuoteSelected}
        onExplainSelected={onExplainSelected}
        resolveSender={() => ({ name: 'Bot', avatar: null })}
        getMessageTime={() => undefined}
        getMessageBlocks={() => [{ type: 'text', content: 'answer' }] as never}
      />,
    );
    return { onQuoteSelected, onExplainSelected };
  };

  it('passes the selected text to the existing quote and explain handlers', () => {
    const { onQuoteSelected, onExplainSelected } = renderList({ messageId: 'm1', text: 'answer', rect: {} as DOMRect });
    fireEvent.click(screen.getByRole('button', { name: '引用选中文字' }));
    fireEvent.click(screen.getByRole('button', { name: '解释选中文字' }));
    expect(onQuoteSelected).toHaveBeenCalledWith('answer');
    expect(onExplainSelected).toHaveBeenCalledWith('answer');
  });

  it('warns instead of acting when nothing is selected', () => {
    const { onQuoteSelected, onExplainSelected } = renderList(null);
    fireEvent.click(screen.getByRole('button', { name: '引用选中文字' }));
    fireEvent.click(screen.getByRole('button', { name: '解释选中文字' }));
    expect(onQuoteSelected).not.toHaveBeenCalled();
    expect(onExplainSelected).not.toHaveBeenCalled();
    expect(mockNotifyWarning).toHaveBeenCalledWith('请先用光标圈选要引用的文字');
    expect(mockNotifyWarning).toHaveBeenCalledWith('请先用光标圈选要解释的文字');
  });
});
