import { Badge } from '@/components/ui';
import type { ReactNode } from 'react';

export function approvalTime(value: number | string | null | undefined): string {
  if (value === null || value === undefined) return '未记录';
  const date = new Date(typeof value === 'number' ? value * 1000 : value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString('zh-CN', { hour12: false }) : '时间不可用';
}

export function ApprovalStatus({
  status,
  pendingUnconfirmed = false,
}: {
  status: string | null | undefined;
  pendingUnconfirmed?: boolean;
}) {
  const known = {
    pending: { text: '待审批', tone: 'warning' },
    approved: { text: '已同意', tone: 'success' },
    rejected: { text: '已驳回', tone: 'error' },
  } as const;
  const value =
    status && Object.prototype.hasOwnProperty.call(known, status) ? known[status as keyof typeof known] : null;
  return (
    <Badge tone={value?.tone ?? 'neutral'}>
      {status === 'pending' && pendingUnconfirmed ? '待确认' : value?.text ?? status ?? '状态未知'}
    </Badge>
  );
}

// Display-only identity comparison, equivalent to the backend's normalizeApprovalEmployee.
const approvalEmployeeKey = (id: string) => id.trim().replace(/^0+/, '') || '0';

export function ApprovalPeople({
  ids,
  names,
  approvedBy = [],
  rejectedBy = [],
}: {
  ids: string[] | null;
  names: string[] | null;
  approvedBy?: string[];
  rejectedBy?: string[];
}) {
  if (ids === null) return <span className="text-xs text-muted-foreground">历史未记录</span>;
  if (!ids.length) return <span className="text-xs text-muted-foreground">无</span>;
  const approved = new Set(approvedBy.map(approvalEmployeeKey));
  const rejected = new Set(rejectedBy.map(approvalEmployeeKey));
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label="人员名单">
      {ids.map((id, index) => (
        <li key={`${id}:${index}`} className="rounded-md border border-border bg-background px-2 py-1 text-xs">
          <span>{names?.[index] || id}</span>
          {names?.[index] && <span className="ml-1 font-mono text-muted-foreground">{id}</span>}
          {approved.has(approvalEmployeeKey(id)) && <span className="ml-1 text-success">已同意</span>}
          {rejected.has(approvalEmployeeKey(id)) && <span className="ml-1 text-destructive">已驳回</span>}
        </li>
      ))}
    </ul>
  );
}

export function ApprovalSnapshot({ label, value }: { label: string; value: string | null }) {
  return (
    <details className="rounded-lg border border-border bg-muted/20">
      <summary className="cursor-pointer px-3 py-2 text-xs font-medium">{label}</summary>
      {value === null ? (
        <p className="px-3 pb-3 text-xs text-muted-foreground">不可用或无查看权限</p>
      ) : (
        <pre className="approval-workbench-json mx-3 mb-3 max-h-72 overflow-auto rounded-md bg-background p-3 text-xs">
          {value}
        </pre>
      )}
    </details>
  );
}

export function ApprovalSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-3 rounded-xl border border-border bg-card p-4">
      <h3 className="text-sm font-semibold text-foreground">{title}</h3>
      {children}
    </section>
  );
}
