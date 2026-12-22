/**
 * Client-side intent helpers for Todo PV/UV statistics.
 *
 * Analytics only ever records an explicit user action. Page entry is reported
 * once per real navigation; a browser reload of the same page is deliberately
 * swallowed so refresh does not inflate list/detail PV.
 */

export type TodoUsageAction =
  | 'list_view'
  | 'detail_view'
  | 'search'
  | 'create'
  | 'dima_import';

export type TodoUsagePageAction = 'list_view' | 'detail_view';

export interface TodoUsageTarget {
  spaceId: number;
  todoId?: string;
}

let documentEntryConsumed = false;

/**
 * The first page entry after a document load is the only one that can be a
 * browser reload. Later SPA navigations are real re-entries and always count.
 */
export function shouldRecordPageEntry(navigationType?: string): boolean {
  if (!documentEntryConsumed) {
    documentEntryConsumed = true;
    return navigationType !== 'reload';
  }
  return true;
}

export function currentDocumentNavigationType(): string | undefined {
  if (typeof performance === 'undefined' || typeof performance.getEntriesByType !== 'function') {
    return undefined;
  }
  const entry = performance.getEntriesByType('navigation')[0] as
    | (PerformanceEntry & { type?: string })
    | undefined;
  return typeof entry?.type === 'string' ? entry.type : undefined;
}

export function createTodoUsageEventId(): string {
  const randomUuid = globalThis.crypto?.randomUUID?.();
  if (randomUuid) return `todouse_${randomUuid.replace(/-/g, '')}`;
  return `todouse_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
}

/** Test-only reset for the module-level document entry guard. */
export function resetTodoUsageEntryStateForTests(): void {
  documentEntryConsumed = false;
}
