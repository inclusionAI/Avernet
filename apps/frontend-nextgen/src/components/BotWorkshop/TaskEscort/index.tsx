import { Empty } from '@/components/ui/Empty';
import type { BotDomain } from '@/services/botWorkshop';
import React from 'react';
import TaskEscortFlowConfig from '../TaskEscortFlowConfig';

export interface TaskEscortProps {
  bot?: BotDomain;
  editable: boolean;
}

const TaskEscort: React.FC<TaskEscortProps> = ({ bot, editable }) => {
  if (!bot) {
    return (
      <div className="flex min-h-full flex-col bg-card">
        <div className="flex h-14 shrink-0 items-center border-b border-divider bg-card px-8 lg:px-10">
          <div className="min-w-0">
            <h2 className="m-0 text-sm font-semibold">任务护航</h2>
            <p className="m-0 mt-0.5 truncate text-xs text-muted-foreground">配置 Bot 的工作流与版本绑定。</p>
          </div>
        </div>
        <div className="px-5 py-4">
          <Empty compact title="请选择一个 Bot" description="任务护航配置需要绑定具体 Bot。" />
        </div>
      </div>
    );
  }

  return (
    <div className="flex min-h-full flex-col bg-card">
      <div className="flex h-14 shrink-0 items-center border-b border-divider bg-card px-8 lg:px-10">
        <div className="min-w-0">
          <h2 className="m-0 text-sm font-semibold">任务护航</h2>
          <p className="m-0 mt-0.5 truncate text-xs text-muted-foreground">配置 Bot 的工作流与版本绑定。</p>
        </div>
      </div>
      <div className="px-5 py-4">
        <TaskEscortFlowConfig
          key={JSON.stringify([bot.id, bot.ownerId, bot.spaceId])}
          botOwnerId={bot.spaceId}
          bindingOwnerId={bot.ownerId}
          botId={bot.id}
          serviceMode={bot.serviceMode}
          editable={editable}
          enabled
        />
      </div>
    </div>
  );
};

export default TaskEscort;
