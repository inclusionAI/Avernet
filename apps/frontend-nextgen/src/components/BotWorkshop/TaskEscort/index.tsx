import type { BotDomain } from '@/services/botWorkshop';
import React from 'react';

export interface TaskEscortProps {
  bot?: BotDomain;
}

const TaskEscort: React.FC<TaskEscortProps> = () => (
  <div className="flex min-h-full flex-col bg-card">
    <div className="flex h-14 shrink-0 items-center border-b border-divider bg-card px-8 lg:px-10">
      <div className="min-w-0">
        <h2 className="m-0 text-sm font-semibold">任务护航</h2>
        <p className="m-0 mt-0.5 truncate text-xs text-muted-foreground">配置护航流程，跟踪并分析 Bot 任务的执行日志。</p>
      </div>
    </div>
  </div>
);

export default TaskEscort;
