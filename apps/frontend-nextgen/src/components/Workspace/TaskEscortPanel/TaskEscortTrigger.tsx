import { IconButton } from '@/components/ui';
import { cn } from '@/utils/cn';
import { ShieldCheck } from 'lucide-react';

/** 对话页与 Bot 工坊共用同一个任务护航入口。 */
export function TaskEscortTrigger({ open, onClick }: { open: boolean; onClick: () => void }) {
  return (
    <IconButton
      label="任务护航"
      icon={<ShieldCheck className="size-4" />}
      size="sm"
      onClick={onClick}
      aria-pressed={open}
      aria-expanded={open}
      aria-controls="task-escort-panel"
      data-task-escort-trigger
      data-workspace-panel-trigger
      className={cn('rounded-md text-muted-foreground', open && 'bg-selected text-foreground')}
    />
  );
}
