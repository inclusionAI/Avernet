import {
  currentDocumentNavigationType,
  shouldRecordPageEntry,
  type TodoUsagePageAction,
  type TodoUsageTarget,
} from '@/domain/todos/usageTracking';
import { reportTodoUsage } from '@/services/todos/todoUsageService';
import { useCallback, useRef } from 'react';

const DUPLICATE_PAGE_ENTRY_WINDOW_MS = 1_000;

/**
 * Report page-entry usage once per real navigation.
 *
 * The hook swallows the duplicate effect invocation React StrictMode performs
 * in development, and consults the document-level guard so an F5 reload of the
 * list or detail page is not counted as a fresh entry.
 */
export function useTodoUsageTracking() {
  const lastPageEntry = useRef<{ key: string; at: number } | null>(null);

  const trackPageEntry = useCallback((action: TodoUsagePageAction, target: TodoUsageTarget) => {
    const key = `${action}:${target.spaceId}:${target.todoId ?? ''}`;
    const now = Date.now();
    if (lastPageEntry.current?.key === key && now - lastPageEntry.current.at < DUPLICATE_PAGE_ENTRY_WINDOW_MS) {
      return;
    }
    lastPageEntry.current = { key, at: now };
    if (!shouldRecordPageEntry(currentDocumentNavigationType())) return;
    void reportTodoUsage(action, target);
  }, []);

  return { trackPageEntry };
}
