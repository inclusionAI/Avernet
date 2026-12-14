/** @jest-environment jsdom */
import { ConversationSessionBatchCleanupDialog } from '@/pages/Workspace/Chat/components/ConversationSessionBatchCleanupDialog';
import type { BotChatSessionView } from '@/services/workspace/botSessionService';
import { jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const session = (sessionId: string, title: string, gmtModified = '2026-12-14T10:00:00Z'): BotChatSessionView => ({
  sessionId,
  botId: 'bot-1',
  title,
  messageCount: 1,
  gmtCreate: gmtModified,
  gmtModified,
});

const renderDialog = (overrides?: {
  preview?: jest.Mock;
  remove?: jest.Mock;
  onOpenChange?: jest.Mock;
  onCompleted?: jest.Mock;
}) => {
  const preview =
    overrides?.preview ??
    jest.fn(async () => ({
      ok: true,
      message: '',
      items: [session('s1', 'tmp-alpha'), session('s2', 'tmp-beta')],
      scanned: 3,
      truncated: false,
    }));
  const remove =
    overrides?.remove ?? jest.fn(async () => ({ ok: true, deleted: 2, failed: 0, message: '已删除 2 个会话。' }));
  const onOpenChange = overrides?.onOpenChange ?? jest.fn();
  const onCompleted = overrides?.onCompleted ?? jest.fn();
  render(
    <ConversationSessionBatchCleanupDialog
      open
      botName="测试 Bot"
      onOpenChange={onOpenChange}
      onPreview={preview as never}
      onRemove={remove as never}
      onCompleted={onCompleted}
    />,
  );
  return { preview, remove, onOpenChange, onCompleted };
};

async function matchSessions(pattern = 'tmp-') {
  fireEvent.change(screen.getByRole('textbox', { name: '会话名称匹配模式' }), { target: { value: pattern } });
  await userEvent.click(screen.getByRole('button', { name: '匹配会话' }));
}

describe('ConversationSessionBatchCleanupDialog', () => {
  it('空模式不发起扫描，并提示输入匹配模式', async () => {
    const { preview } = renderDialog();
    await userEvent.click(screen.getByRole('button', { name: '匹配会话' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('请输入会话名称的模糊匹配模式');
    expect(preview).not.toHaveBeenCalled();
  });

  it('预览命中列表并默认全选，可取消全选后再逐条选择', async () => {
    const { preview } = renderDialog();
    await matchSessions();
    expect(preview).toHaveBeenCalledWith('tmp-');
    expect(await screen.findByText('共匹配到 2 条会话（已扫描 3 条）')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '删除选中（2）' })).toBeEnabled();

    await userEvent.click(screen.getByRole('button', { name: '取消全选' }));
    expect(screen.getByRole('button', { name: '删除选中（0）' })).toBeDisabled();

    await userEvent.click(screen.getByRole('checkbox', { name: '选择会话 tmp-alpha' }));
    expect(screen.getByRole('button', { name: '删除选中（1）' })).toBeEnabled();
  });

  it('二次确认展示删除数量；取消不删除，确认后按选中 id 调用删除并刷新预览', async () => {
    const { remove } = renderDialog();
    await matchSessions();
    await userEvent.click(screen.getByRole('button', { name: '取消全选' }));
    await userEvent.click(screen.getByRole('checkbox', { name: '选择会话 tmp-beta' }));
    await userEvent.click(screen.getByRole('button', { name: '删除选中（1）' }));

    const confirm = await screen.findByRole('alertdialog', { name: '确认批量删除会话' });
    expect(within(confirm).getByText(/将删除 1 个会话/)).toBeInTheDocument();
    await userEvent.click(within(confirm).getByRole('button', { name: '取消' }));
    expect(remove).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole('button', { name: '删除选中（1）' }));
    await userEvent.click(await screen.findByRole('button', { name: '确认删除' }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith(['s2']));
    expect(await screen.findByRole('status')).toHaveTextContent('已删除 2 个会话。');
  });

  it('部分失败时重新扫描并保留服务端真实结果', async () => {
    const preview = jest
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        message: '',
        items: [session('s1', 'tmp-alpha'), session('s2', 'tmp-beta')],
        scanned: 2,
        truncated: false,
      })
      .mockResolvedValueOnce({
        ok: true,
        message: '',
        items: [session('s2', 'tmp-beta')],
        scanned: 2,
        truncated: false,
      });
    const remove = jest.fn(async () => ({ ok: false, deleted: 1, failed: 1, message: '已删除 1 个会话，1 个失败。' }));
    renderDialog({ preview, remove });
    await matchSessions();
    await userEvent.click(screen.getByRole('button', { name: '删除选中（2）' }));
    await userEvent.click(await screen.findByRole('button', { name: '确认删除' }));

    await waitFor(() => expect(remove).toHaveBeenCalledWith(['s1', 's2']));
    await waitFor(() => expect(preview).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('共匹配到 1 条会话（已扫描 2 条）')).toBeInTheDocument();
  });
});
