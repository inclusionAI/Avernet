import { ChatMessageSkeleton } from '@/components/Workspace/ChatPanel/ChatMessageSkeleton';
import { PrimaryNavToggle } from '@/components/Workspace/PrimaryNav';
import { Button, Empty, IconButton } from '@/components/ui';
import { List, Loader2, MessageSquare, Plus } from 'lucide-react';
import type { ConversationSessionPlaceholderModel } from '../hooks/useConversationSessionPlaceholder';
import { CallerModeBanner } from './CallerModeBanner';

export function ConversationSessionPlaceholder({
  model,
  onOpenSessionList,
}: {
  model: ConversationSessionPlaceholderModel;
  onOpenSessionList(): void;
}) {
  return (
    <section aria-label={`${model.botName} 的会话`} className="flex min-w-0 flex-1 flex-col bg-background">
      {/* 首次会话 409113 的部署等待期，占位场景同样挂载 Caller 引导条：
          等待原因、已等待时长、实例阶段进度与失败重试入口都与正式会话舞台一致，
          不再只在 StandardConversationStageContainer 可见（CR 反馈 #2）。 */}
      <CallerModeBanner bot={model.bot} userId={model.userId} onRetry={model.retryCreate} />
      {/* 占位顶行（加载/失败/空态也保留 <lg 顶行双入口）：壳内一级导航入口与页头同构，
          置于「打开会话列表」左侧——无页头阶段不回退到壳的独立条带，避免阶段切换条带闪跳；
          壳外/精简路由下导航入口自动为 null，仅剩会话列表入口。 */}
      <div className="ml-12 mt-2 flex items-center gap-1 self-start lg:hidden">
        <PrimaryNavToggle />
        <IconButton label="打开会话列表" icon={<List className="h-4 w-4" />} onClick={onOpenSessionList} />
      </div>
      {model.status === 'loading' ? (
        // 目标 Bot 会话列表在途（深链/删除回退进入未选态）：借用 ChatMessageSkeleton 的
        // 「誊写稿」占位，用户随后点行后 ChatPanel 仍以同一骨架装载消息，全程同一画布语言；
        // 本段仅短暂在途，读屏话术覆写为「加载会话列表」。
        <ChatMessageSkeleton ariaLabel="加载会话列表" />
      ) : (
        <div className="flex flex-1 items-center justify-center">
          <Empty
            icon={<MessageSquare className="h-5 w-5" />}
            title={
              model.status === 'error'
                ? '加载会话失败'
                : model.status === 'empty'
                ? `${model.botName} 暂无会话`
                : model.status === 'favorite-empty'
                ? '暂无已收藏会话'
                : model.status === 'archive-empty'
                ? '暂无已归档会话'
                : model.status === 'archive-unselected'
                ? '请选择一个归档会话'
                : '请选择一个会话'
            }
            description={
              model.status === 'error'
                ? model.error
                : model.status === 'empty'
                ? model.callerMode
                  ? model.callerPreparing
                    ? '正在为你准备专属实例，首次进入需要稍等片刻，完成后会自动进入会话。'
                    : '创建会话后，即可开始与此 Bot 对话；首次进入会为你准备专属实例。'
                  : '创建会话后，即可开始与此 Bot 对话。'
                : model.status === 'favorite-empty'
                ? '切换到全部会话查看已有会话，或创建新会话。'
                : model.status === 'archive-empty'
                ? '切换到全部会话查看已有会话，或从左侧筛选恢复归档。'
                : model.status === 'archive-unselected'
                ? '可从左侧查看消息摘要，或恢复需要继续对话的会话。'
                : '请从左侧列表选择会话；如尚未加载目标会话，可继续加载更多。'
            }
            action={
              model.status === 'empty' ? (
                <Button
                  disabled={model.creating}
                  leftIcon={
                    model.creating && model.callerMode ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Plus className="h-4 w-4" />
                    )
                  }
                  onClick={() => void model.create()}
                >
                  {model.creating
                    ? model.callerMode
                      ? '正在准备专属实例…'
                      : '创建中…'
                    : '创建会话'}
                </Button>
              ) : model.status === 'error' ? (
                <Button variant="outline" onClick={model.retry}>
                  重试
                </Button>
              ) : model.status === 'favorite-empty' || model.status === 'archive-empty' ? (
                <Button variant="outline" onClick={model.showAll}>
                  查看全部会话
                </Button>
              ) : undefined
            }
          />
        </div>
      )}
    </section>
  );
}
