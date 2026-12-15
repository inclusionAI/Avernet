/** @jest-environment jsdom */
import { PublishProgressModal } from '@/components/BotWorkshop/PublishProgressModal';
import type { BotDomain } from '@/services/botWorkshop';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { toast } from 'sonner';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    listLifecycle: jest.fn(),
    canRollbackPublication: jest.fn(),
    rollbackPublication: jest.fn(),
    restartLifecycle: jest.fn(),
  },
}));
// Stub PublishProgressSection: render the slot AND drive onProgress to a
// SUCCESS terminal so the rollback button surfaces (for ordering) + can-rollback
// fetch fires. onProgress must run in an effect (not render) — calling setState
// during render trips the renderLoopTripwire mock.
jest.mock('@/components/BotWorkshop/PublishProgressSection', () => ({
  PublishProgressSection: ({
    onProgress,
    rollbackSlot,
  }: {
    onProgress?: (p: { status?: string; timeline?: object }) => void;
    rollbackSlot?: React.ReactNode;
  }) => {
    const { useEffect } = require('react');
    useEffect(() => {
      onProgress?.({ status: 'SUCCESS', timeline: { gmt_create: 't', gmt_modified: 't' } });
    }, [onProgress]);
    return <div data-testid="section">{rollbackSlot}</div>;
  },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const svc = jest.requireMock('@/services/botWorkshop/botEditorService').botEditorService;

const makeBot = (over: Partial<BotDomain> = {}): BotDomain =>
  ({
    id: 'bot-1',
    name: 'Service Bot',
    ownerId: 'owner-1',
    serviceMode: 'service',
    lifecycle: 'running',
    runtime: { engine: 'openclaw' },
    actions: ['view', 'restart_publish', 'offline'],
    ...over,
  }) as unknown as BotDomain;

beforeEach(() => {
  jest.clearAllMocks();
  svc.listLifecycle.mockResolvedValue([
    { publicationId: 17, internalStatus: 'success', status: 'running' },
  ]);
  svc.canRollbackPublication.mockResolvedValue({ canRollback: false, reason: '无前驱' });
});

const baseProps = (over: Partial<Parameters<typeof PublishProgressModal>[0]> = {}) => ({
  bot: makeBot(),
  publicationId: 17,
  version: 3,
  internalStatus: 'success',
  userId: 'u1',
  onRestartPublish: jest.fn(),
  onClose: jest.fn(),
  ...over,
});

test('正式运行(success)：重新发布按钮在回滚前面、蓝色、可点击时粗体', async () => {
  render(<PublishProgressModal {...baseProps()} />);
  await waitFor(() => expect(svc.canRollbackPublication).toHaveBeenCalled());
  const restart = screen.getByRole('button', { name: '重新发布' });
  const rollback = screen.getByRole('button', { name: '回滚' });
  // 重新发布 precedes 回滚 in DOM order.
  expect(restart.compareDocumentPosition(rollback) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // enabled (granted + openclaw + success) → bold + blue.
  expect(restart).not.toBeDisabled();
  expect(restart.className).toContain('font-bold');
  expect(restart.className).toContain('text-blue-600');
});

test('点击重新发布：弹确认框，确认后调 restartLifecycle(online)、停车后自动关闭弹窗', async () => {
  svc.restartLifecycle.mockResolvedValue(undefined);
  // 初始 listLifecycle 返回 success(让重新发布按钮渲染);重启后的阻塞轮询
  // 返回 online_pub(模拟后端停车完成)→ 轮询检测到部署中 → 自动关弹窗。
  svc.listLifecycle
    .mockResolvedValueOnce([{ publicationId: 17, internalStatus: 'success', status: 'running' }])
    .mockResolvedValue([{ publicationId: 17, internalStatus: 'online_pub', status: 'deploying' }]);
  const onClose = jest.fn();
  const onRestartPublish = jest.fn();
  render(<PublishProgressModal {...baseProps({ onClose, onRestartPublish })} />);
  await waitFor(() => expect(svc.canRollbackPublication).toHaveBeenCalled());
  // Clicking 重新发布 opens a confirm dialog (does NOT submit yet).
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '重新发布' }));
  });
  expect(svc.restartLifecycle).not.toHaveBeenCalled();
  // The confirm dialog's confirm button shares the label; clicking the last
  // 重新发布 button (in the alertdialog) submits.
  await act(async () => {
    const dialogs = screen.getAllByRole('button', { name: '重新发布' });
    fireEvent.click(dialogs[dialogs.length - 1]);
  });
  await waitFor(() => expect(svc.restartLifecycle).toHaveBeenCalledWith('bot-1', 'online', 'owner-1'));
  expect(toast.success).toHaveBeenCalledWith('重新发布请求已提交');
  // 阻塞轮询检测到 online_pub → 自动解锁 + 关弹窗 + 静默刷新。
  await waitFor(() => expect(onClose).toHaveBeenCalled(), { timeout: 5000 });
  expect(onRestartPublish).toHaveBeenCalled();
});

test('teclaw runtime：不渲染重新发布按钮（不支持重启）', async () => {
  render(<PublishProgressModal {...baseProps({ bot: makeBot({ runtime: { engine: 'teclaw' } as BotDomain['runtime'] }) })} />);
  await waitFor(() => expect(svc.canRollbackPublication).toHaveBeenCalled());
  expect(screen.queryByRole('button', { name: '重新发布' })).not.toBeInTheDocument();
});

test('无 restart_publish 授权：按钮渲染但 disabled（非粗体）', async () => {
  render(<PublishProgressModal {...baseProps({ bot: makeBot({ actions: ['view', 'offline'] }) })} />);
  await waitFor(() => expect(svc.canRollbackPublication).toHaveBeenCalled());
  const restart = screen.getByRole('button', { name: '重新发布' });
  expect(restart).toBeDisabled();
  expect(restart.className).not.toContain('font-bold');
});

test('部署中(online_pub)：不渲染重新发布按钮（非稳定态，不能重启）', async () => {
  // The modal refreshes internalStatus from the lifecycle list; make it return
  // online_pub so the record reads as mid-deploy (not a stable restart terminal).
  // can-rollback fetch is skipped for non success/failed, so wait on the section.
  svc.listLifecycle.mockResolvedValue([
    { publicationId: 17, internalStatus: 'online_pub', status: 'deploying' },
  ]);
  render(<PublishProgressModal {...baseProps({ internalStatus: 'online_pub' })} />);
  await waitFor(() => expect(screen.getByTestId('section')).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: '重新发布' })).not.toBeInTheDocument();
});
