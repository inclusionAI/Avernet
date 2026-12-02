import { Button, Empty, Spin } from '@/components/ui';
import type { TodoProgress } from '@/domain/todos/models';
import { AlertTriangle } from 'lucide-react';
import { TodoProgressStageItem } from './TodoProgressStageItem';
import { TodoRolloutSelector } from './TodoRolloutSelector';

export function TodoProgressPanel({
  progress,
  ownerBotUserIdMap,
  loading,
  error,
  onRetry,
  onExpandStage,
  onSelectRollout,
}: {
  progress: TodoProgress | null;
  ownerBotUserIdMap: Record<string, string>;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onExpandStage: (stageCode: string) => void | Promise<void>;
  onSelectRollout: (rolloutId: number) => void;
}) {
  if (loading && !progress) {
    return <Spin tip="执行进度加载中…" className="py-8" />;
  }

  if (error && !progress) {
    return (
      <Empty
        title="执行进度加载失败"
        description={error}
        action={
          <Button variant="secondary" onClick={onRetry}>
            重试
          </Button>
        }
      />
    );
  }

  if (!progress) return <Empty title="暂无执行进度" description="请刷新后查看任务进度。" />;

  return (
    <section aria-label="执行阶段进度" className="space-y-4">
      {progress.runtimeUnavailable ? (
        <div className="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
          <div>
            <p className="m-0 font-medium">Product Runtime 暂不可用</p>
            <p className="mt-1 m-0">以下固定阶段仍然可信，但运行状态可能不是最新。</p>
          </div>
        </div>
      ) : null}

      {progress.runtimeErrorCode === 'product_stage_details_unavailable' ? (
        <div className="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p className="m-0">子步骤加载失败，请重试。</p>
        </div>
      ) : null}
      <TodoRolloutSelector
        rollouts={progress.rollouts ?? []}
        onSelectRollout={onSelectRollout}
      />

      <ol className="m-0 list-none p-0">
        {progress.stages.map((stage, index) => (
          <TodoProgressStageItem
            key={stage.stageInstanceId}
            stage={stage}
            canViewSession={progress.runtimeKind === 'product_collet'}
            ownerBotUserIdMap={ownerBotUserIdMap}
            isCurrent={progress.currentStageCode === stage.code}
            isLast={index === progress.stages.length - 1}
            onExpandStage={onExpandStage}
          />
        ))}
      </ol>
    </section>
  );
}
