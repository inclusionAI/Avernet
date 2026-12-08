import { Button } from '@/components/ui/Button';
import { issueSnapshotKey } from '@/domain/taskEscortParity/evolution';
import {
  sameRepairGenerationTarget,
  type RepairCandidates,
  type RepairGenerationTarget,
  type RepairItem,
} from '@/domain/taskEscortParity/repairTypes';
import type { useRepairGeneration } from '@/hooks/taskEscortParity/useRepairGeneration';

export type RepairGeneration = ReturnType<typeof useRepairGeneration>;

export function generationTarget(data: RepairCandidates | null): RepairGenerationTarget | null {
  const binding = data?.activeSnapshot;
  const s = binding?.snapshot;
  return binding?.status === 'resolved' &&
    s?.kind === 'deployment' &&
    s.workflowId === data?.workflowId &&
    Number.isSafeInteger(s.workflowVersion) &&
    Number(s.workflowVersion) > 0 &&
    Number.isSafeInteger(s.deployNumber) &&
    Number(s.deployNumber) > 0 &&
    typeof s.configDigest === 'string' &&
    /^[a-f0-9]{64}$/.test(s.configDigest)
    ? { targetSnapshotKey: issueSnapshotKey(binding), targetConfigDigest: s.configDigest }
    : null;
}

export function generationBlocker(data: RepairCandidates | null, canEdit: boolean) {
  if (!data) return '请先成功读取当前版本的修复建议。';
  if (!canEdit || !data.canEdit) return '当前账号无权生成优化任务。';
  if (!data.capabilities.generation) return '生成服务尚未配置。';
  if (data.capabilities.reviewedGeneration !== true) return '服务端尚未提供可核对的草稿生成能力。';
  if (!generationTarget(data)) return '当前生效部署未确认，暂不能生成。';
  return '';
}

export type SelectableRepairItem = RepairItem & { selectionDigest: string };

export function canSelectRepair(item: RepairItem): item is SelectableRepairItem {
  return (
    item.sourceAvailable === true &&
    item.state === 'pending' &&
    !item.activeTaskId &&
    typeof item.selectionDigest === 'string' &&
    /^[a-f0-9]{64}$/.test(item.selectionDigest)
  );
}

export function GenerationRecovery({
  generation,
  canEdit,
  retryTarget,
}: {
  generation: RepairGeneration;
  canEdit: boolean;
  retryTarget: RepairGenerationTarget | null;
}) {
  if (!generation.requests.length && !generation.message) return null;
  return (
    <div className="space-y-2 text-xs text-muted-foreground">
      {generation.message && <p role="alert">{generation.message}</p>}
      {generation.requests.map(({ status, input, targetLabel, message }) => {
        const matchesTarget = retryTarget !== null && sameRepairGenerationTarget(input, retryTarget);
        const canRetry = canEdit && !generation.busy && matchesTarget;
        return (
          <div key={input.requestId} className="space-y-2 break-all">
            {status === 'creating' && <p role="status">正在提交优化任务…</p>}
            {status === 'checking' && <p role="status">正在核对原生成请求…</p>}
            {message && <p role={status === 'retryable' ? 'status' : 'alert'}>{message}</p>}
            {status !== 'creating' && (
              <>
                <p>原提交目标：{targetLabel}</p>
                <p>原选建议：{input.itemIds.join('、')}</p>
              </>
            )}
            {(status === 'unknown' || status === 'retryable') && (
              <div className="flex flex-wrap gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!canEdit || generation.busy}
                  onClick={() => generation.lookup(input.requestId)}
                >
                  核对生成请求
                </Button>
                {status === 'retryable' && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={!canRetry}
                    onClick={() => generation.retry(input.requestId, retryTarget)}
                  >
                    重试原生成请求
                  </Button>
                )}
              </div>
            )}
            {status === 'retryable' && retryTarget && !matchesTarget && (
              <p>当前生效部署或配置已变化。可继续核对原请求，但不能重试原生成请求。</p>
            )}
          </div>
        );
      })}
    </div>
  );
}
