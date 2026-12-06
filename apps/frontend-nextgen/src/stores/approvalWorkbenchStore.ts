import type {
  ApprovalFilters,
  ApprovalPage,
  ApprovalPageSize,
  ApprovalRole,
  ApprovalTab,
} from '@/domain/approvalWorkbench';
import { createStore } from 'zustand/vanilla';

export type WorkbenchFilters = Omit<ApprovalFilters, 'workflowId'>;

interface ApprovalWorkbenchState {
  filters: WorkbenchFilters;
  role: ApprovalRole;
  tab: ApprovalTab;
  pageSize: ApprovalPageSize;
  cursors: (string | undefined)[];
  pageIndex: number;
  version: number;
  page: ApprovalPage | null;
  isLoading: boolean;
  error: unknown;
  setFilters: (patch: Partial<WorkbenchFilters>) => void;
  setRole: (role: ApprovalRole) => void;
  setTab: (tab: ApprovalTab) => void;
  setPageSize: (size: ApprovalPageSize) => void;
  nextPage: (cursor: string) => void;
  previousPage: () => void;
  refresh: () => void;
  setRead: (version: number, patch: Partial<Pick<ApprovalWorkbenchState, 'page' | 'isLoading' | 'error'>>) => void;
}

const firstPage = { cursors: [undefined], pageIndex: 0, page: null, isLoading: true, error: null };

/** Per-scope, pure state. Controllers, aborts, promises and drafts belong outside the store. */
export function createApprovalWorkbenchStore() {
  return createStore<ApprovalWorkbenchState>((set) => ({
    ...firstPage,
    filters: {},
    role: 'approver',
    tab: 'pending',
    pageSize: 20,
    version: 0,
    setFilters: (patch) =>
      set((state) => ({
        ...firstPage,
        filters: { ...state.filters, ...patch },
        role: patch.role ?? state.role,
        tab: patch.personalStatus ?? state.tab,
        version: state.version + 1,
      })),
    setRole: (role) => set((state) => ({ ...firstPage, role, version: state.version + 1 })),
    setTab: (tab) => set((state) => ({ ...firstPage, tab, version: state.version + 1 })),
    setPageSize: (pageSize) => set((state) => ({ ...firstPage, pageSize, version: state.version + 1 })),
    nextPage: (cursor) =>
      set((state) => ({
        cursors: [...state.cursors.slice(0, state.pageIndex + 1), cursor],
        pageIndex: state.pageIndex + 1,
        version: state.version + 1,
        page: null,
        isLoading: true,
        error: null,
      })),
    previousPage: () =>
      set((state) =>
        state.pageIndex === 0
          ? state
          : {
              pageIndex: state.pageIndex - 1,
              version: state.version + 1,
              page: null,
              isLoading: true,
              error: null,
            },
      ),
    refresh: () => set((state) => ({ ...firstPage, version: state.version + 1 })),
    setRead: (version, patch) => set((state) => (state.version === version ? patch : state)),
  }));
}
