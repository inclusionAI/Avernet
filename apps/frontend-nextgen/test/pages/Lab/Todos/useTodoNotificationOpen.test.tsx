/** @jest-environment jsdom */
import { renderHook } from '@testing-library/react';
import { useTodoNotificationOpen } from '@/pages/Lab/Todos/components/useTodoNotificationOpen';
import { notificationService } from '@/services/admin/notificationService';

jest.mock('@/services/admin/notificationService', () => ({
  notificationService: {
    openNotification: jest.fn().mockResolvedValue({ data: true }),
  },
}));
jest.mock('@/utils/errorToast', () => ({ safeReportError: jest.fn() }));

const openNotification = notificationService.openNotification as jest.Mock;

describe('useTodoNotificationOpen', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('从通知 deep link 进入待办详情时上报打开事实', async () => {
    const search =
      '?focus=interaction&from=todo_notification&notification_id=21&source=dingtalk_card';

    renderHook(() => useTodoNotificationOpen('todo-1', search));

    expect(openNotification).toHaveBeenCalledWith(21, 'dingtalk_card', 'todo-1');
  });

  it('同一页面挂载期间重复渲染不会重复上报', () => {
    const search =
      '?focus=interaction&from=todo_notification&notification_id=21&source=inbox';
    const rendered = renderHook((props: [string, string]) => useTodoNotificationOpen(...props), {
      initialProps: ['todo-1', search] as [string, string],
    });

    rendered.rerender(['todo-1', search]);

    expect(openNotification).toHaveBeenCalledTimes(1);
    expect(openNotification).toHaveBeenCalledWith(21, 'inbox', 'todo-1');
  });

  it.each([
    ['', ''],
    ['?focus=interaction', 'todo-1'],
    ['?from=todo_notification&notification_id=0&source=inbox', 'todo-1'],
    ['?from=todo_notification&notification_id=21&source=bbs', 'todo-1'],
  ])('非待办通知入口不上报: %s', (search, todoId) => {
    renderHook(() => useTodoNotificationOpen(todoId, search));

    expect(openNotification).not.toHaveBeenCalled();
  });
});
