import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import type { ContainerScaleApproval, ContainerSnapshot } from '@/services/botWorkshop/botContainerService';

const approvalLabel: Record<string, string> = {
  PROCESSING: '审批中',
  AGREED: '已通过，等待执行',
  EXECUTING: '执行中',
  EXECUTED: '已执行',
  DISAGREED: '已拒绝',
  CANCEL: '已撤销',
};

export interface ContainerScalePanelProps {
  snapshot: ContainerSnapshot;
  delta: string;
  deltaValid: boolean;
  targetCount?: number;
  submittingScale: boolean;
  scaleApproval?: ContainerScaleApproval;
  scaleApprovalUrl?: string;
  onDeltaChange: (value: string) => void;
  onSubmit: () => void;
}

export function ContainerScalePanel({
  snapshot,
  delta,
  deltaValid,
  targetCount,
  submittingScale,
  scaleApproval,
  scaleApprovalUrl,
  onDeltaChange,
  onSubmit,
}: ContainerScalePanelProps) {
  return (
    <div className="space-y-5">
      <div className="rounded-lg border border-border bg-muted/30 p-4">
        <p className="text-sm text-muted-foreground">当前实例数</p>
        <p className="mt-1 text-2xl font-semibold text-foreground">{snapshot.summary.total}</p>
        <p className="mt-2 text-xs text-muted-foreground">
          输入正数扩容、负数缩容；目标数 = 当前实例数 + 输入的差值。审批通过后才会执行。
        </p>
      </div>
      <div className="max-w-md space-y-2">
        <label htmlFor="container-scale-delta" className="text-sm font-medium text-foreground">
          扩容数量
        </label>
        <Input
          id="container-scale-delta"
          type="number"
          step="1"
          inputMode="numeric"
          value={delta}
          placeholder="例如 2 或 -1"
          onChange={(event) => onDeltaChange(event.target.value)}
        />
        <p className="text-xs text-muted-foreground">
          当前 {snapshot.summary.total} 个实例
          {deltaValid ? `，审批通过后目标为 ${targetCount} 个` : '，请输入非零整数且目标至少为 1'}
        </p>
        <Button onClick={onSubmit} disabled={!deltaValid} loading={submittingScale}>
          提交审批
        </Button>
      </div>
      {scaleApproval ? (
        <div className="rounded-lg border border-border p-4 text-sm">
          <p className="font-medium text-foreground">最近一次扩缩容审批</p>
          <p className="mt-1 text-muted-foreground">
            状态：{approvalLabel[scaleApproval.status] || scaleApproval.status}
            {scaleApproval.targetCount !== undefined ? `；目标 ${scaleApproval.targetCount} 个实例` : ''}
          </p>
          {scaleApprovalUrl ? (
            <Button
              variant="link"
              className="mt-1 h-auto p-0"
              onClick={() => window.open(scaleApprovalUrl, '_blank', 'noopener,noreferrer')}
            >
              查看审批
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
