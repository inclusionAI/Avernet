import type { TodoUsageAction, TodoUsageTarget } from '@/domain/todos/usageTracking';
import { createTodoUsageEventId } from '@/domain/todos/usageTracking';
import { recordTodoUsageEvent } from '@/services/backendApi/todos/todoController';

/**
 * Fire-and-forget usage reporting.
 *
 * Statistics are a side channel: a telemetry failure must never fail the Todo
 * interaction itself. The controller also suppresses the global error toast.
 */
export async function reportTodoUsage(
  action: TodoUsageAction,
  target: TodoUsageTarget,
): Promise<boolean> {
  try {
    await recordTodoUsageEvent({
      action,
      spaceId: target.spaceId,
      ...(target.todoId ? { todoId: target.todoId } : {}),
      clientEventId: createTodoUsageEventId(),
    });
    return true;
  } catch {
    return false;
  }
}
