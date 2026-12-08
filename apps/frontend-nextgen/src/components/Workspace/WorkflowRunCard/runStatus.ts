import { overviewStatusLabels } from '@/domain/taskEscortParity/overview';
import {
  Ban,
  Check,
  Circle,
  CircleDashed,
  CircleHelp,
  Clock3,
  LoaderCircle,
  Pause,
  SkipForward,
  X,
} from 'lucide-react';

/** Pair every tone with a distinct glyph and a readable label (also used on the timeline). */
export function runStatus(status: string | null) {
  if (status === null)
    return { label: '暂无执行记录', Icon: CircleDashed, tint: 'border-border bg-muted text-muted-foreground' };
  const knownLabel = overviewStatusLabels[status];
  const label = typeof knownLabel === 'string' ? knownLabel : `未知状态：${status}`;
  switch (status) {
    case 'succeeded':
      return { label, Icon: Check, tint: 'border-success/25 bg-success/10 text-success' };
    case 'running':
    case 'postActionsRunning':
      return { label, Icon: LoaderCircle, tint: 'border-primary/25 bg-primary/10 text-primary' };
    case 'failed':
    case 'aborted':
      return { label, Icon: X, tint: 'border-destructive/25 bg-destructive/10 text-destructive' };
    case 'waiting':
    case 'blocked':
      return { label, Icon: Pause, tint: 'border-warning/40 bg-warning/10 text-foreground' };
    case 'queued':
      return { label, Icon: Clock3, tint: 'border-border bg-muted text-muted-foreground' };
    case 'skipped':
      return { label, Icon: SkipForward, tint: 'border-border bg-muted text-muted-foreground' };
    case 'cancelled':
    case 'canceled':
      return { label, Icon: Ban, tint: 'border-border bg-muted text-muted-foreground' };
    case 'pending':
      return { label, Icon: Circle, tint: 'border-border bg-muted text-muted-foreground' };
    default:
      return { label, Icon: CircleHelp, tint: 'border-border bg-muted text-muted-foreground' };
  }
}
