import { Badge } from '@/components/ui/Badge';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { BotCliDeliveryStatus, BotEditorCliState } from '@/domain/botEditor';

const deliveryLabels: Record<BotCliDeliveryStatus, string> = {
  pending: '待安装',
  running: '安装中',
  succeeded: '已安装',
  failed: '失败',
  cancelled: '已取消',
};

export function CliDeliveryBadge({ state }: { state?: BotEditorCliState }) {
  if (!state) return null;
  if (state.legacyRuntime) return <Badge>运行时已安装 · 未纳管（legacy_runtime）</Badge>;
  const status = state.status;
  if (!status) return state.installed ? <Badge tone="success">已安装</Badge> : null;
  const uninstalling = state.desired === false;
  const label =
    uninstalling && status === 'pending'
      ? '待卸载'
      : uninstalling && status === 'running'
      ? '卸载中'
      : uninstalling && status === 'succeeded'
      ? '已卸载'
      : deliveryLabels[status];
  const badge = (
    <Badge tone={status === 'failed' ? 'error' : status === 'succeeded' ? 'success' : 'neutral'}>{label}</Badge>
  );
  if (!state.lastOperationId) return badge;
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span tabIndex={0}>{badge}</span>
        </TooltipTrigger>
        <TooltipContent>操作 ID：{state.lastOperationId}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
