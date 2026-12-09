import type { OverviewRun } from '@/domain/taskEscortParity/overviewTypes';
import type { RunActionKind } from '@/hooks/taskEscortParity/useRunActions';
import { Button } from './OverviewShared';

export const runActionLabels: Record<RunActionKind, string> = { analyze: '分析', rerun: '重跑', repair: '自动修复', approval: '审批', delete: '删除' };
export function RunActionsBar({ run, compact = false, onOpen }: { run: OverviewRun; compact?: boolean; onOpen: (kind: RunActionKind, run: OverviewRun) => void }) {
  return (
    <div className="flex flex-wrap gap-1" aria-label={`运行操作 ${run.id}`}>
      {(Object.keys(runActionLabels) as RunActionKind[]).map((kind) => (
        <Button key={kind} variant="outline" size="sm" aria-label={`${runActionLabels[kind]} ${run.id}`} className={compact ? 'h-7 px-1.5 text-[10px]' : ''} onClick={() => onOpen(kind, run)}>
          {runActionLabels[kind]}
        </Button>
      ))}
    </div>
  );
}
