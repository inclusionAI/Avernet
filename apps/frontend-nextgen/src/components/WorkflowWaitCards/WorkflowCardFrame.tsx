import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui';
import { cn } from '@/utils/cn';
import { Hand, ShieldCheck } from 'lucide-react';
import type { ReactNode } from 'react';

export function WorkflowCardFrame({
  title,
  kind,
  status,
  tone = 'pending',
  children,
}: {
  title: string;
  kind: 'approval' | 'human';
  status: string;
  tone?: 'pending' | 'success' | 'error' | 'muted';
  children: ReactNode;
}) {
  const Icon = kind === 'approval' ? ShieldCheck : Hand;
  return (
    <Card
      className="my-2 w-full max-w-xl overflow-hidden shadow-sm"
      aria-label={kind === 'approval' ? '工作流审批卡片' : '工作流人工确认卡片'}
    >
      <CardHeader className="gap-3 border-b border-border px-4 py-3">
        <div className="flex min-w-0 items-start gap-2.5">
          <span className="rounded-lg bg-primary/10 p-2 text-primary">
            <Icon className="h-4 w-4" aria-hidden />
          </span>
          <div className="min-w-0">
            <p className="mb-1 text-xs text-muted-foreground">{kind === 'approval' ? '流程审批' : '人工确认'}</p>
            <CardTitle className="break-words text-sm">{title}</CardTitle>
          </div>
        </div>
        <span
          aria-live="polite"
          className={cn(
            'shrink-0 rounded-full px-2 py-1 text-xs',
            tone === 'pending' && 'bg-primary/10 text-primary',
            tone === 'success' && 'bg-success/10 text-success',
            tone === 'error' && 'bg-destructive/10 text-destructive',
            tone === 'muted' && 'bg-muted text-muted-foreground',
          )}
        >
          {status}
        </span>
      </CardHeader>
      <CardContent className="space-y-4 p-4 text-sm">{children}</CardContent>
    </Card>
  );
}

export function WorkflowCardError({ message }: { message: string }) {
  return (
    <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive">
      {message}
    </p>
  );
}
