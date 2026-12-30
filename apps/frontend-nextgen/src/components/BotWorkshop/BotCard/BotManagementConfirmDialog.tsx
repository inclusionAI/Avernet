import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import type { BotDomain } from '@/domain/botWorkshop';
import { AlertTriangle } from 'lucide-react';
import { useState } from 'react';
import { actionLabel, type BotCardManagementAction } from './config';

interface BotManagementConfirmDialogProps {
  bot: BotDomain;
  action?: BotCardManagementAction;
  onAction: (action: BotCardManagementAction, bot: BotDomain) => Promise<void>;
  onCancel: () => void;
}

export function BotManagementConfirmDialog({ bot, action, onAction, onCancel }: BotManagementConfirmDialogProps) {
  const [loading, setLoading] = useState(false);
  return (
    <ConfirmDialog
      open={Boolean(action)}
      loading={loading}
      title={action === 'leave_collaboration' ? (
        <span className="flex items-center gap-2">
          <AlertTriangle aria-hidden className="size-5 text-destructive" />
          退出 Bot 协作？
        </span>
      ) : action === 'delete' ? '确认删除 Bot' : action ? actionLabel[action] : '确认'}
      description={
        action === 'leave_collaboration'
          ? '退出后，你将失去此 Bot 的管理和编辑权限，当前编辑锁会释放。团队空间成员身份保留；能否继续对话按 Bot 使用权限判断。重新参与需再次获得授权。'
          : action === 'delete'
          ? `删除「${bot.name}」后无法恢复。`
          : action === 'activate'
          ? `将重新启动已回收的「${bot.name}」，激活完成后可继续使用。`
          : action === 'upgrade'
          ? '开启后不可逆，确认将此 Bot 转换为服务 Bot？'
          : action === 'engine_restart'
          ? '仅重启引擎进程，不重建容器。'
          : '将重新拉起整个 Bot 容器，现有会话可能中断。'
      }
      confirmText={action === 'leave_collaboration' ? '退出协作' : action === 'delete' ? '删除' : '确认'}
      confirmVariant={action === 'delete' || action === 'leave_collaboration' ? 'destructive' : 'primary'}
      onCancel={onCancel}
      onConfirm={async () => {
        if (!action) return;
        setLoading(true);
        try {
          await onAction(action, bot);
          onCancel();
        } catch {
          // Failure feedback is handled by the action service; keep the dialog open for retry.
        } finally {
          setLoading(false);
        }
      }}
    />
  );
}
