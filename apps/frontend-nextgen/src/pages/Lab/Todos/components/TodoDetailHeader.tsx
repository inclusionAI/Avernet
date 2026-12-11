import { Badge, Button } from '@/components/ui';
import type { TodoRecord } from '@/domain/todos/models';
import { TODO_STATUS_CLASS, resolveTodoStatusLabel } from '@/domain/todos/status';
import { cn } from '@/utils/cn';
import { history } from '@umijs/max';
import { ArrowLeft } from 'lucide-react';

/** 待办详情页头：返回入口、标题和状态标识。 */
export function TodoDetailHeader({ todo, returnSearch = '' }: { todo: TodoRecord; returnSearch?: string }) {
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
          {resolveTodoStatusLabel(todo.status, todo.pendingActionKind, todo.stateReason)}
        </Badge>
      </div>
    </header>
  );
}
