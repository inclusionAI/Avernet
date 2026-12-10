import { Badge, Button, ConfirmDialog } from '@/components/ui';
import type { TodoRecord } from '@/domain/todos/models';
import { TODO_STATUS_CLASS, TODO_STATUS_LABEL } from '@/domain/todos/status';
import { cn } from '@/utils/cn';
import { history } from '@umijs/max';
import { ArrowLeft } from 'lucide-react';

interface TodoDetailHeaderProps {
  todo: TodoRecord;
  returnSearch?: string;
  canCancel?: boolean;
  cancelling?: boolean;
  onCancel?: (reason?: string) => void | Promise<unknown>;
}

/** 待办详情页头：返回入口、标题、状态标识与取消入口。 */
export function TodoDetailHeader({
  todo,
  returnSearch = '',
  canCancel = false,
  cancelling = false,
  onCancel,
}: TodoDetailHeaderProps) {
  return (
    <header className="border-b border-divider bg-background px-4 pt-6 pb-4 sm:px-6 lg:px-10">
      <div className="mx-auto flex w-full max-w-[1200px] items-center gap-3">
        <Button
          variant="ghost"
          size="icon"
          aria-label="返回待办列表"
          className="size-8 rounded-lg bg-muted/70 hover:bg-muted"
          onClick={() => history.push(`/lab/todos${returnSearch}`)}
        >
          <ArrowLeft className="size-4" aria-hidden />
        </Button>
        <h1 className="m-0 min-w-0 truncate text-[18px] font-semibold tracking-tight text-foreground">
          {todo.title}
        </h1>
        <Badge className={cn("shrink-0 border-0 px-2 py-0.5 text-xs", TODO_STATUS_CLASS[todo.status])}>
          {TODO_STATUS_LABEL[todo.status]}
        </Badge>
        {canCancel ? (
          <ConfirmDialog
            title="取消待办"
            description="取消后不会再继续执行，已产生的进度和产物仍会保留。"
            confirmText="确认取消"
            cancelText="暂不取消"
            confirmVariant="destructive"
            onConfirm={async () => {
              await onCancel?.();
            }}
          >
            <Button variant="destructive" size="sm" className="ml-auto shrink-0" disabled={cancelling}>
              取消待办
            </Button>
          </ConfirmDialog>
        ) : null}
      </div>
    </header>
  );
}
