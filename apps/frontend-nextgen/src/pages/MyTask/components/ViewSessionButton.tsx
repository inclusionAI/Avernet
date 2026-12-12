import { Button } from '@/components/ui/Button';
import type { TaskListItem } from '@/domain/tasks/models';
import { resolveSingleConversationBotTarget } from '@/pages/internal/taskTodoSessionNavigation';
import { useTaskSidePanelStore } from '@/stores/taskSidePanelStore';
import { getCollaborationBotConversationUrl, getCollaborationGroupConversationUrl } from '@/utils/collaborationSquare';
import { history } from '@umijs/max';
import { MessageCircle } from 'lucide-react';
import { getUserTaskSessionSource } from '../userTaskUtils';

/**
 * 查看会话：按 session 形态 / 任务来源分流跳转路由。
 * - 协作群(source_type=coop_group 或 session 以 bcs_grp_ 开头) → 协作群页(/workspace/collaboration)，
 *   groupId 优先取 source_group_id，缺失时从 bcs_grp session 截取前缀(协作群页亦可异步反查)。
 *   仅历史行残留 source_group_id、没有会话 ID 时仍按群打开，覆盖「只记得发起群」的场景。
 * - 单 bot → 对话页(/workspace/chat)，按 owner_bot_id 从已管理 Bot 目录解析实际 owner user id，
 *   再拼成 bot_id:owner_user_id；任务 owner_user_id 实际是创建人，不参与路由。
 */
interface ViewSessionButtonProps {
  record: TaskListItem;
  label?: string;
  displayVariant?: 'default' | 'lab';
  ownerBotUserIdMap: Record<string, string>;
}

export function ViewSessionButton({
  record,
  label = '查看会话',
  displayVariant = 'default',
  ownerBotUserIdMap,
}: ViewSessionButtonProps) {
  const { sessionId, groupId, isGroup: isGroupTask } = getUserTaskSessionSource(record);
  const singleBotTarget = isGroupTask
    ? null
    : resolveSingleConversationBotTarget(record.owner_bot_id, ownerBotUserIdMap);
  const conversationUrl = isGroupTask
    ? groupId || sessionId
      ? getCollaborationGroupConversationUrl(groupId || null, sessionId)
      : null
    : sessionId && singleBotTarget
    ? getCollaborationBotConversationUrl(`${singleBotTarget.botId}:${singleBotTarget.ownerId}`, sessionId)
    : null;
  if (!conversationUrl) return null;

  return (
    <Button
      variant={displayVariant === 'lab' ? 'link' : 'secondary'}
      className={displayVariant === 'lab' ? 'h-7 rounded-md px-1.5 text-[13px] font-normal text-primary no-underline hover:bg-primary/10 hover:text-primary' : undefined}
      size="sm"
      leftIcon={displayVariant === 'lab' ? undefined : <MessageCircle className="size-4" />}
      onClick={() => {
        // 任务列表点击行携带焦点任务；目标会话按该任务而不是“最新任务”恢复 TaskPanel。
        useTaskSidePanelStore.getState().markTaskPanelOpenIntent(record.task_id);
        history.push(conversationUrl);
      }}
    >
      {label}
    </Button>
  );
}
