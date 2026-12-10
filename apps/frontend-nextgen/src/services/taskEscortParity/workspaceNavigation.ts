import type { PageId } from '@/domain/taskEscortWorkspace/types';

const detailKeys = [
  'baseline',
  'current',
  'repairTaskId',
  'repairRunId',
  'repairDiagnosisId',
  'approvalId',
  'runId',
  'analysisId',
  'issueSignature',
  'issueId',
  'nodeId',
  'stepId',
  'experienceId',
  'suggestionId',
];

/** A requested destination or resource must not be replaced by the bare-route introduction. */
export function hasWorkspaceTarget(search: string): boolean {
  const query = new URLSearchParams(search);
  return ['view', 'tab', 'evoTab', 'workflowId', ...detailKeys].some((key) => query.has(key));
}

const aliases: Record<string, PageId> = {
  dashboard: 'dashboard',
  runs: 'runs',
  overview: 'runs',
  workbench: 'workbench',
  issues: 'issues',
  diagnosis: 'issues',
  suggestions: 'issues',
  experiences: 'experiences',
  remedies: 'experiences',
  editor: 'editor',
  settings: 'settings',
  management: 'settings',
};
export function readWorkspacePage(search: string): PageId {
  const query = new URLSearchParams(search);
  const view = query.get('view');
  // 无参数或非法深链统一落「运行概览」：数据大盘仅管理员可见，不能成为普通用户首屏。
  if (view) return Object.prototype.hasOwnProperty.call(aliases, view) ? aliases[view] : 'runs';
  const tab = query.get('tab');
  if (tab === 'evolution') return query.get('evoTab') === 'remedies' ? 'experiences' : 'issues';
  if (!tab) return query.has('approvalId') ? 'workbench' : 'runs';
  return Object.prototype.hasOwnProperty.call(aliases, tab) ? aliases[tab] : 'runs';
}

/**
 * 问题页筛选/抽屉写入 URL 的状态键。换空间后这些键同样属于残留深链，
 * 否则上一个空间的筛选与抽屉状态会被带到新空间（AC-6：换空间清除残留深链）。
 */
const issueStateKeys = [
  'issueSort',
  'issueSeverity',
  'issueNodeId',
  'issueFailureMode',
  'issuePage',
  'issuePageSize',
  'issueVersionScope',
  'issueHistorical',
  'issueTab',
  'issueScope',
  'issueSnapshot',
];

/** 深链键（工作流/运行/问题/节点等）在切换空间后必须全部失效，避免串用上一个空间的数据。 */
export const workspaceDeepLinkKeys = ['workflowId', ...detailKeys, ...issueStateKeys];

/** 清除跨空间的残留深链，并保留当前视图/周期/host 等非数据选择参数。 */
export function clearWorkspaceDeepLinks(search: string): string {
  const query = new URLSearchParams(search);
  let changed = false;
  for (const key of workspaceDeepLinkKeys) {
    if (query.has(key)) {
      query.delete(key);
      changed = true;
    }
  }
  if (!changed) return search;
  const next = query.toString();
  return next ? `?${next}` : '';
}

/** Product guidance is an overlay on the current real selection, not another workspace page. */
export function workspaceProductNavigationSearch(search: string, open: boolean): string {
  const query = new URLSearchParams(search);
  if (open) query.set('productNavigation', '1');
  else query.delete('productNavigation');
  const next = query.toString();
  return next ? `?${next}` : '';
}

export function workspaceNavigationSearch(
  search: string,
  page: PageId,
  params: Record<string, string | undefined> = {},
): string {
  const query = new URLSearchParams(search);
  // Leaving an ID-only link abandons the unconfirmed card before navigation fills in the default workflow.
  if (
    page !== 'workbench' &&
    !query.has('workflowId') &&
    query.has('approvalId') &&
    readWorkspacePage(search) === 'workbench'
  ) {
    query.delete('approvalId');
  }
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined) query.delete(key);
    else query.set(key, value);
  }
  const target = page;
  query.delete('demo');
  query.delete('productNavigation');
  query.set('view', target);
  const tab = {
    dashboard: 'dashboard',
    runs: 'overview',
    workbench: 'workbench',
    issues: 'evolution',
    experiences: 'evolution',
    editor: 'editor',
    settings: 'management',
  }[target];
  query.set('tab', tab);
  if (target === 'issues' || target === 'experiences')
    query.set('evoTab', target === 'issues' ? 'diagnosis' : 'remedies');
  else query.delete('evoTab');
  return `?${query.toString()}`;
}

export function workspaceSelectionSearch(search: string, id: string, currentId: string): string {
  const query = new URLSearchParams(search);
  query.delete('demo');
  query.delete('productNavigation');
  if (query.has('approvalId') && readWorkspacePage(search) === 'workbench') {
    // Preserve the page even when approvalId was the only routing marker.
    if (!query.has('view') && !query.has('tab')) query.set('view', 'workbench');
    // A deliberate pick abandons an unscoped link, even if it is the implicit first workflow.
    if (!query.has('workflowId')) query.delete('approvalId');
  }
  query.set('workflowId', id);
  if (id !== currentId) {
    for (const key of detailKeys) query.delete(key);
  }
  return `?${query.toString()}`;
}

export function readApprovalLinkId(value: string | null): number | null {
  return value !== null && /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : null;
}

/** Both the embedded history entry and the standalone share link identify the resolved workflow. */
export function workspaceApprovalSearch(search: string, workflowId: string, id: number | null): string {
  return workspaceNavigationSearch(search, 'workbench', {
    workflowId,
    approvalId: id === null ? undefined : String(id),
  });
}
