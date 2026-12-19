import { notificationService } from '@/services/admin/notificationService';
import { safeReportError } from '@/utils/errorToast';
import { useEffect, useRef } from 'react';

type NotificationOpenSource = 'inbox' | 'dingtalk_card';

interface OpenRequest {
  notificationId: number;
  source: NotificationOpenSource;
  targetId: string;
}

const NOTIFICATION_OPEN_FROM = 'todo_notification';

function parseOpenRequest(search: string, todoId: string): OpenRequest | null {
  if (!todoId) return null;
  const query = new URLSearchParams(search);
  if (query.get('from') !== NOTIFICATION_OPEN_FROM) return null;
  const rawNotificationId = query.get('notification_id');
  if (!/^[1-9][0-9]*$/.test(rawNotificationId ?? '')) return null;
  const source = query.get('source');
  if (source !== 'inbox' && source !== 'dingtalk_card') return null;
  return { notificationId: Number(rawNotificationId), source, targetId: todoId };
}

/** 从通知 deep link 进入待办详情页时，上报 recipient-scoped notification_opened 事实。 */
export function useTodoNotificationOpen(todoId: string | undefined, search: string) {
  const submittedKeyRef = useRef('');
  const effectKey = `${todoId ?? ''}\n${search}`;

  useEffect(() => {
    const request = todoId ? parseOpenRequest(search, todoId) : null;
    if (!request || submittedKeyRef.current === effectKey) return;
    // 同一次页面挂载只上报一次；浏览器刷新/重新进入仍会计入新的 open_count。
    submittedKeyRef.current = effectKey;
    void notificationService.openNotification(
      request.notificationId,
      request.source,
      request.targetId,
    ).then((result) => {
      if (result.error) {
        safeReportError(new Error(result.error.message), {
          title: '通知打开记录上报失败',
        });
      }
      if (result.unsupported) {
        safeReportError(new Error('当前用户身份未就绪，无法记录通知打开'), {
          title: '通知打开记录上报失败',
        });
      }
    });
  }, [effectKey, search, todoId, submittedKeyRef]);
}
