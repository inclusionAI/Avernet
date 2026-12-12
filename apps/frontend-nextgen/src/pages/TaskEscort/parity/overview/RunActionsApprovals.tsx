import { Button, Empty, ReadFeedback } from './OverviewShared';
import type { useRunActionResources } from '@/hooks/taskEscortParity/useRunActionResources';

type Resources = ReturnType<typeof useRunActionResources>;
export function RunActionsApprovals({ resources, onSelect }: { resources: Resources; onSelect: (id: number) => void }) {
  const { approvals } = resources;
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted-foreground">仅显示当前工作流和 Run 的审批。查看详情后由服务端核验是否可处理；运行状态不代表审批状态。</p>
      <ReadFeedback state={approvals} label="运行审批" />
      {!approvals.loading && !approvals.error && approvals.data && (approvals.data.items.length ? (
        <ul className="space-y-2">
          {approvals.data.items.map((card) => (
            <li key={card.cardId} className="flex items-center justify-between gap-3 rounded-lg border border-border p-3">
              <div className="min-w-0 text-xs">
                <p className="break-words">{card.message || `审批 #${card.cardId}`}</p>
                <p className="mt-1 text-muted-foreground">{({ pending: '待审批', approved: '已通过', rejected: '已拒绝' })[card.status]} · 节点 {card.nodeId}</p>
              </div>
              <Button size="sm" variant="outline" onClick={() => onSelect(card.cardId)}>查看审批 #{card.cardId}</Button>
            </li>
          ))}
        </ul>
      ) : <Empty compact title="此页没有匹配的审批记录" description="不会从运行状态或当前页结果推断已全部审批。" />)}
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={approvals.loading} onClick={approvals.refresh}>刷新审批</Button>
        {resources.cursor && <Button size="sm" variant="outline" disabled={approvals.loading} onClick={() => resources.setCursor(undefined)}>返回首批审批</Button>}
        {approvals.data?.nextCursor && <Button size="sm" variant="outline" disabled={approvals.loading} onClick={() => resources.setCursor(approvals.data!.nextCursor!)}>下一批审批</Button>}
      </div>
    </div>
  );
}
