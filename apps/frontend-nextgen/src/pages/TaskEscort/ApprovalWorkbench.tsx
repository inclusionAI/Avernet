import { Badge, Button, Empty, Segmented, Spin } from '@/components/ui';
import { useTaskEscortHistory, useTaskEscortLocation } from '@/contexts/TaskEscortNavigationContext';
import type { ApprovalPageSize, ApprovalRole, ApprovalTab } from '@/domain/approvalWorkbench';
import { useApprovalWorkbench, type ApprovalScope } from '@/hooks/approvalWorkbench';
import { extractErrorMessage, getErrorStatus } from '@/utils/requestErrorHandler';
import { ChevronLeft, ChevronRight, RefreshCw, ShieldCheck } from 'lucide-react';
import './ApprovalWorkbench.css';
import { ApprovalWorkbenchDetail } from './ApprovalWorkbenchDetail';
import { ApprovalWorkbenchFilters, ApprovalWorkbenchSelect } from './ApprovalWorkbenchFilters';
import { ApprovalWorkbenchTable } from './ApprovalWorkbenchTable';

function ApprovalWorkbenchContent({ scope }: { scope: ApprovalScope }) {
  const state = useApprovalWorkbench(scope);
  const history = useTaskEscortHistory();
  const location = useTaskEscortLocation();
  const rawId = new URLSearchParams(location.search).get('approvalId');
  const selectedId =
    rawId !== null && /^[1-9]\d*$/.test(rawId) && Number.isSafeInteger(Number(rawId)) ? Number(rawId) : null;
  const navigateDetail = (id: number | null) => {
    const current = history.location;
    const query = new URLSearchParams(current.search);
    query.set('view', 'workbench');
    query.set('tab', 'workbench');
    query.delete('productNavigation');
    query.delete('demo');
    if (id === null) query.delete('approvalId');
    else query.set('approvalId', String(id));
    history.push(`${current.pathname}?${query}${current.hash}`);
  };
  const closeDetail = () => {
    if (rawId !== null) navigateDetail(null);
  };
  const roleOptions: Array<{ value: ApprovalRole; label: string }> = [
    { value: 'approver', label: '审批人是我' },
    { value: 'notifier', label: '通知人是我' },
  ];
  const error = !scope.ready ? scope.error : state.principalError ?? state.error;
  const status = getErrorStatus(error);
  const unavailable =
    !scope.ready ||
    !!scope.loading ||
    !!scope.error ||
    !state.principal ||
    state.isPrincipalLoading ||
    !!state.principalError;
  const loading = (!scope.ready && scope.loading) || state.isPrincipalLoading || state.isLoading;
  const retry = () => {
    if (!scope.ready) scope.retry?.();
    else if (!state.principal || state.principalError) void state.retryPrincipal();
    else void state.refresh();
  };
  return (
    <div className="approval-workbench space-y-4" data-testid="approval-workbench">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight text-foreground">审批工作台</h2>
          <p className="mt-1 text-xs leading-5 text-muted-foreground">查看待办、核对审批依据，并追踪已提交的决定。</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {!unavailable && state.principal && (
            <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
              <ShieldCheck className="size-3.5" aria-hidden />
              当前操作者 <span className="font-mono text-foreground">{state.principal.userId}</span>
              {state.principal.isAdmin && <Badge tone="outline">管理员</Badge>}
            </span>
          )}
          <Button variant="outline" size="sm" loading={!!loading} onClick={retry}>
            <RefreshCw className="size-3.5" aria-hidden />
            刷新审批
          </Button>
        </div>
      </header>
      <section className="overflow-hidden rounded-xl border border-border bg-card" aria-label="审批列表">
        <div className="flex flex-wrap items-center justify-between gap-3 p-4">
          <Segmented
            value={state.tab === 'pending' ? 'pending' : 'handled'}
            aria-label="审批分类"
            options={[
              { value: 'pending', label: '待审批' },
              { value: 'handled', label: '已办' },
            ]}
            onChange={(tab) => {
              state.setTab(tab);
              closeDetail();
            }}
          />
          <div className="flex flex-wrap items-center gap-3">
            <Segmented
              value={state.role}
              aria-label="审批角色"
              options={roleOptions}
              onChange={(role) => {
                state.setRole(role);
                closeDetail();
              }}
            />
            {state.tab !== 'pending' && (
              <ApprovalWorkbenchSelect
                label="已办决定"
                value={state.tab}
                onChange={(value) => {
                  state.setTab(value as ApprovalTab);
                  closeDetail();
                }}
                options={[
                  { value: 'handled', label: '全部已办' },
                  { value: 'approved', label: '已同意' },
                  { value: 'rejected', label: '已驳回' },
                ]}
              />
            )}
          </div>
        </div>
        <ApprovalWorkbenchFilters
          filters={state.filters}
          setFilters={state.setFilters}
          isAdmin={state.principal?.isAdmin === true}
          disabled={unavailable}
          onChange={closeDetail}
        />
        {error ? (
          <div role="alert">
            <Empty
              title={status === 401 ? '请先登录后查看审批' : status === 403 ? '无权访问审批工作台' : '审批读取失败'}
              description={extractErrorMessage(error, '审批服务暂不可用，请刷新重试。')}
              action={
                <Button variant="outline" onClick={retry}>
                  重试读取
                </Button>
              }
            />
          </div>
        ) : loading ? (
          <div role="status" aria-live="polite">
            <Spin tip="正在读取审批" />
          </div>
        ) : unavailable ? (
          <Empty
            title="审批身份尚未就绪"
            description="完成当前身份验证后，即可读取有权查看的审批。"
            action={
              <Button variant="outline" onClick={retry}>
                重新验证身份
              </Button>
            }
          />
        ) : state.items.length ? (
          <ApprovalWorkbenchTable items={state.items} role={state.role} onOpen={navigateDetail} />
        ) : (
          <Empty
            title={state.tab === 'pending' ? '没有匹配的待审批记录' : '没有匹配的已办记录'}
            description="当前结果仅包含有权查看的网页审批卡。可调整已应用条件后重新查询。"
          />
        )}
        <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-border bg-muted/20 px-4 py-3">
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <span>每页</span>
            <ApprovalWorkbenchSelect
              label="每页审批条数"
              value={String(state.pageSize)}
              disabled={unavailable || state.isLoading}
              options={[10, 20, 50, 100].map((size) => ({ value: String(size), label: `${size} 条` }))}
              onChange={(value) => {
                state.setPageSize(Number(value) as ApprovalPageSize);
                closeDetail();
              }}
            />
            {!error && !loading && state.page && <span aria-live="polite">本页 {state.items.length} 条</span>}
          </div>
          <div className="flex items-center gap-3 text-xs text-muted-foreground">
            <span>第 {state.pageIndex} 页</span>
            <Button
              variant="outline"
              size="sm"
              disabled={unavailable || state.isLoading || !state.hasPreviousPage}
              onClick={() => {
                state.previousPage();
                closeDetail();
              }}
            >
              <ChevronLeft className="size-3.5" aria-hidden />
              上一页
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={unavailable || state.isLoading || !state.hasNextPage}
              onClick={() => {
                state.nextPage();
                closeDetail();
              }}
            >
              下一页
              <ChevronRight className="size-3.5" aria-hidden />
            </Button>
          </div>
        </footer>
      </section>
      {rawId !== null && selectedId === null && (
        <p role="alert" className="text-sm text-destructive">
          审批链接中的 ID 无效。
          <Button variant="link" size="sm" onClick={closeDetail}>
            关闭详情
          </Button>
        </p>
      )}
      {selectedId !== null && (
        <ApprovalWorkbenchDetail
          key={`${scope.key}:${scope.userId ?? ''}:${selectedId}`}
          scope={scope}
          id={selectedId}
          onClose={closeDetail}
          onResolved={state.refresh}
        />
      )}
    </div>
  );
}

export function ApprovalWorkbench({ scope }: { scope: ApprovalScope }) {
  // Remount before a changed identity can retain a previous viewer's drafts or detail.
  return <ApprovalWorkbenchContent key={`${scope.key}:${scope.userId ?? ''}`} scope={scope} />;
}
