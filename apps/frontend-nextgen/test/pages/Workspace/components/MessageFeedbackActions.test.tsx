/** @jest-environment jsdom */
import { MessageCopyAction, MessageInteractionToolbar } from '@/components/Workspace/MessageInteractionToolbar';
import { submitMessageFeedback } from '@/services/backendApi/chat/messageFeedbackController';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/components/ui/Tooltip', () => ({
  TooltipProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  Tooltip: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  TooltipTrigger: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  TooltipContent: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
jest.mock('@/services/backendApi/chat/messageFeedbackController');

const submitMock = submitMessageFeedback as jest.MockedFunction<typeof submitMessageFeedback>;

beforeEach(() => {
  // Radix Popper 定位在 jsdom 中需要 ResizeObserver 桩（同 BotTable.test 既有模式）。
  Object.defineProperty(globalThis, 'ResizeObserver', {
    configurable: true,
    value: class ResizeObserverMock {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });
  submitMock.mockReset().mockResolvedValue({ id: 1, message_id: 'm1' });
});

const feedbackSlot = {
  messageId: 'm1',
  messageContent: 'Bot 回复正文',
  userMessageId: 'u1',
  userMessageContent: '用户提问',
  sessionKey: 'sk-1',
  botId: 'bot-a',
  ownerId: 'owner-b',
};

function renderToolbar(overrides?: { feedback?: typeof feedbackSlot | undefined; disabled?: boolean }) {
  const feedback =
    overrides && 'feedback' in overrides
      ? overrides.feedback
      : overrides?.disabled !== undefined
        ? { ...feedbackSlot, disabled: overrides.disabled }
        : feedbackSlot;
  // 落位气泡下方常显操作行（MessageCopyAction 行），非 Bubble actions 悬浮槽（实测修正）。
  return render(
    <MessageCopyAction
      align="left"
      withinContentColumn
      onCopy={jest.fn()}
      feedback={feedback}
    />,
  );
}

describe('MessageCopyAction 反馈槽位', () => {
  it('未传 feedback 槽位时不渲染点赞/点踩按钮（群聊/只读天然不显示）', () => {
    renderToolbar({ feedback: undefined });
    expect(screen.queryByRole('button', { name: '点赞' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '点踩' })).not.toBeInTheDocument();
  });

  it('Bubble actions 工具栏（MessageInteractionToolbar）不承载反馈按钮', () => {
    render(<MessageInteractionToolbar onCopy={jest.fn()} />);
    expect(screen.queryByRole('button', { name: '点赞' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '点踩' })).not.toBeInTheDocument();
  });

  it('点赞即时提交（inspect 请求上下文走 hook/controller 契约测试）', async () => {
    renderToolbar();
    fireEvent.click(screen.getByRole('button', { name: '点赞' }));
    await waitFor(() => expect(submitMock).toHaveBeenCalledTimes(1));
    expect(submitMock).toHaveBeenCalledWith(
      expect.objectContaining({ feedbackType: 'like', messageId: 'm1', botId: 'bot-a', ownerId: 'owner-b' }),
    );
  });

  it('点踩弹层选原因并提交，携带逗号 join 的 reason 与补充说明', async () => {
    renderToolbar();
    fireEvent.click(screen.getByRole('button', { name: '点踩' }));

    const content = await screen.findByText('这条回答哪里不满意？');
    expect(content).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('回答不相关'));
    fireEvent.click(screen.getByLabelText('内容不准确'));
    fireEvent.change(screen.getByPlaceholderText('补充说明（可选）'), {
      target: { value: '第二段答非所问' },
    });
    fireEvent.click(screen.getByRole('button', { name: '提交' }));

    await waitFor(() => expect(submitMock).toHaveBeenCalledTimes(1));
    expect(submitMock).toHaveBeenCalledWith(
      expect.objectContaining({
        feedbackType: 'dislike',
        reason: '回答不相关,内容不准确',
        comment: '第二段答非所问',
      }),
    );
    // 关闭后焦点不得回归点踩按钮：Radix 默认焦点回 trigger 会令 focus 触发的 Tooltip
    // 自动弹出（实测 bug）；onCloseAutoFocus preventDefault 阻断后 activeElement 不应是点踩按钮。
    expect(document.activeElement).not.toBe(screen.getByRole('button', { name: '点踩' }));
  });

  it('点赞与点踩提交在途时各自按钮显示 loading spinner', async () => {
    renderToolbar();

    // 点赞在途：spinner 落在点赞按钮内；请求完成后消失
    let resolveLike!: (value: unknown) => void;
    submitMock.mockImplementationOnce(
      () => new Promise((resolve) => { resolveLike = resolve; }),
    );
    const likeBtn = screen.getByRole('button', { name: '点赞' });
    fireEvent.click(likeBtn);
    expect(likeBtn.querySelector('.animate-spin')).toBeInTheDocument();
    resolveLike({ id: 1, message_id: 'm1' });
    await waitFor(() => expect(likeBtn.querySelector('.animate-spin')).not.toBeInTheDocument());

    // 点踩提交在途：提交按钮 spinner（Button loading 态）；完成并关闭弹层后提交按钮卸载
    fireEvent.click(screen.getByRole('button', { name: '点踩' }));
    const submitBtn = await screen.findByRole('button', { name: '提交' });
    let resolveDislike!: (value: unknown) => void;
    submitMock.mockImplementationOnce(
      () => new Promise((resolve) => { resolveDislike = resolve; }),
    );
    fireEvent.click(submitBtn);
    expect(submitBtn.querySelector('.animate-spin')).toBeInTheDocument();
    // 点踩按钮（trigger）不受提交在途影响、不出现误挂的 spinner
    expect(screen.getByRole('button', { name: '点踩' }).querySelector('.animate-spin')).not.toBeInTheDocument();
    resolveDislike({ id: 2, message_id: 'm1' });
    await waitFor(() => expect(screen.queryByRole('button', { name: '提交' })).not.toBeInTheDocument());
  });

  it('流式中（disabled）点赞/点踩按钮禁用且不可提交', async () => {
    renderToolbar({ disabled: true });
    const like = screen.getByRole('button', { name: '点赞' }) as HTMLButtonElement;
    const dislike = screen.getByRole('button', { name: '点踩' }) as HTMLButtonElement;
    expect(like).toBeDisabled();
    expect(dislike).toBeDisabled();
    fireEvent.click(like);
    expect(submitMock).not.toHaveBeenCalled();
  });
});
