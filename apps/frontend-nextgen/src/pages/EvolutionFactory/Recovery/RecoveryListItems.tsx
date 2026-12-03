import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import type { DataTableColumn } from '@/components/ui/DataTable';
import { recoveryListEffect, recoveryListStatus, recoveryTime } from '@/domain/recovery/presentation';
import type { RecoveryRecord } from '@/domain/recovery/records';
import { ChevronRight } from 'lucide-react';
import { Hint } from '../shared';
import { OriginalSessionLink, RecoveryBotCell } from './RecoveryBot';
import { RecoveryConclusion } from './RecoveryConclusion';

export const recoveryListWidths = ['w-[220px]', 'w-[160px]', 'w-[108px]', 'w-[88px]', 'w-[232px]', ''];

function StatusBadge({ item }: { item: RecoveryRecord }) {
  const { label, tone } = recoveryListStatus(item);
  return (
    <Badge tone={tone} className="whitespace-nowrap">
      {label}
    </Badge>
  );
}

function EffectBadge({ item }: { item: RecoveryRecord }) {
  const { label, tone } = recoveryListEffect(item);
  return (
    <Badge tone={tone} className="whitespace-nowrap">
      {label}
    </Badge>
  );
}

function SessionCell({ item }: { item: RecoveryRecord }) {
  return (
    <>
      <Hint content={item.sessionKey}>
        <div className="truncate font-mono text-xs text-muted-foreground">{item.sessionKey || '—'}</div>
      </Hint>
      <OriginalSessionLink
        botId={item.botId}
        ownerId={item.entityId}
        sessionKey={item.sessionKey || ''}
        env={item.env}
      />
    </>
  );
}

function TimeCell({ item }: { item: RecoveryRecord }) {
  return (
    <div className="space-y-1 whitespace-nowrap text-[13px] tabular-nums text-muted-foreground">
      <div>诊断：{recoveryTime(item.diagnosedAtMs)}</div>
      {item.taskId && <div>自愈创建：{recoveryTime(item.createdAtMs)}</div>}
    </div>
  );
}

export const recoveryRecordColumns: DataTableColumn<RecoveryRecord>[] = [
  { id: 'bot', header: 'Bot', width: recoveryListWidths[0], cell: (item) => <RecoveryBotCell item={item} /> },
  { id: 'session', header: '会话标识', width: recoveryListWidths[1], cell: (item) => <SessionCell item={item} /> },
  {
    id: 'conclusion',
    header: '诊断结论',
    width: 'w-[200px]',
    cell: (item) => <RecoveryConclusion value={item.conclusion} />,
  },
  { id: 'status', header: '自愈状态', width: recoveryListWidths[2], cell: (item) => <StatusBadge item={item} /> },
  { id: 'effect', header: '恢复结果', width: recoveryListWidths[3], cell: (item) => <EffectBadge item={item} /> },
  { id: 'times', header: '诊断/创建时间', width: recoveryListWidths[4], cell: (item) => <TimeCell item={item} /> },
  {
    id: 'overview',
    header: '任务概述',
    cell: (item) => (
      <div className="flex min-w-0 items-center gap-2">
        <Hint content={item.overview}>
          <div className="line-clamp-2 flex-1 break-words text-[13px] leading-5 text-foreground">{item.overview || '—'}</div>
        </Hint>
        <ChevronRight size={14} className="ml-auto shrink-0 text-muted-foreground" aria-hidden />
      </div>
    ),
  },
];

export function RecoveryCompactList({
  items,
  onOpen,
}: {
  items: RecoveryRecord[];
  onOpen(item: RecoveryRecord): void;
}) {
  return (
    <ul className="m-0 list-none divide-y divide-border p-0">
      {items.map((item) => (
        <li key={item.recordId} className="p-4">
          <div className="grid grid-cols-2 gap-3">
            <div className="min-w-0">
              <div className="text-xs text-muted-foreground">Bot</div>
              <RecoveryBotCell item={item} />
            </div>
            <div className="min-w-0">
              <div className="text-xs text-muted-foreground">会话标识</div>
              <SessionCell item={item} />
            </div>
            <div>
              <div className="mb-1 text-xs text-muted-foreground">自愈状态</div>
              <StatusBadge item={item} />
            </div>
            <div>
              <div className="mb-1 text-xs text-muted-foreground">恢复结果</div>
              <EffectBadge item={item} />
            </div>
          </div>
          <div className="mt-3 flex items-center gap-2 text-sm">
            <span className="text-xs text-muted-foreground">诊断结论</span>
            <RecoveryConclusion value={item.conclusion} />
          </div>
          <div className="my-3">
            <TimeCell item={item} />
          </div>
          <div className="text-xs text-muted-foreground">任务概述</div>
          <p className="my-1 break-words text-[13px] leading-5">{item.overview || '—'}</p>
          <Button size="sm" variant="ghost" type="button" className="px-0 text-primary" onClick={() => onOpen(item)}>
            查看详情 <ChevronRight size={14} aria-hidden />
          </Button>
        </li>
      ))}
    </ul>
  );
}
