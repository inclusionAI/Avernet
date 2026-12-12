import { Button } from '@/components/ui/Button';
import { DataTable } from '@/components/ui/DataTable';
import { Empty } from '@/components/ui/Empty';
import { Pagination } from '@/components/ui/Pagination';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/Tabs';
import { recoveryEffectLabels } from '@/domain/recovery/presentation';
import type { RecoveryRecord, RecoveryRecordStatus } from '@/domain/recovery/records';
import type { RecoveryEffect } from '@/domain/recovery/types';
import { recoveryService } from '@/services/recovery/recoveryService';
import { ListFilter, RefreshCw } from 'lucide-react';
import { useCallback, useState } from 'react';
import { ErrorBox, ListSkeleton, TablePanel, useResource } from '../shared';
import { RecoveryBotFilter, RecoverySettings } from './RecoveryBotOptions';
import { RecoveryFilters, recoveryRecordStatuses } from './RecoveryFilters';
import { RecoveryCompactList, recoveryListWidths, recoveryRecordColumns } from './RecoveryListItems';

const pageSizes = [10, 20, 50];

type ListFilters = {
  botId?: string;
  env?: string;
  botName?: string;
  status?: RecoveryRecordStatus;
  page: number;
  pageSize: number;
};
export function RecoveryList({
  spaceId,
  params,
  setParams,
  onOpen,
  onOpenRecord,
}: {
  spaceId: string;
  params: URLSearchParams;
  setParams(values: Record<string, string | undefined>): void;
  onOpen(taskId: string): void;
  onOpenRecord(recordId: string): void;
}) {
  const settings = params.get('openMonitoringSettings') === '1';
  const setSettings = (open: boolean) => setParams({ tab: 'recovery', openMonitoringSettings: open ? '1' : undefined });
  const size = Number(params.get('recoveryPageSize'));
  const requestedPage = Number(params.get('recoveryPage'));
  const filters: ListFilters = {
    botId: params.get('recoveryBot') || undefined,
    env: params.get('recoveryEnv') || undefined,
    botName: params.get('recoveryBotName') || undefined,
    page: Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1,
    pageSize: pageSizes.includes(size) ? size : 20,
  };
  const status = params.get('recoveryStatus');
  if (recoveryRecordStatuses.some(({ value }) => value === status)) filters.status = status as RecoveryRecordStatus;
  const { botId, env, page, pageSize } = filters;
  const taskStatus = filters.status;
  const needsOwner = params.get('recoveryNeedsOwner') === '1' || undefined;
  const succeeded = params.get('recoverySucceeded') === '1' || undefined;
  const conclusion = params.get('recoveryConclusion') || undefined;
  const rawEffect = params.get('recoveryEffect') || '';
  const effect = rawEffect in recoveryEffectLabels ? (rawEffect as RecoveryEffect) : undefined;
  const startDate = params.get('recoveryStart') || '';
  const endDate = params.get('recoveryEnd') || '';
  const start = startDate ? String(Date.parse(`${startDate}T00:00:00+08:00`)) : 'all';
  const end = endDate ? String(Date.parse(`${endDate}T00:00:00+08:00`) + 86400000) : 'all';
  const [filtersOpen, setFiltersOpen] = useState(false);
  const category = needsOwner ? 'owner' : succeeded ? 'success' : 'all';
  const hasFilters = Boolean(conclusion || taskStatus || effect || startDate || endDate);
  function selectCategory(value: string) {
    setParams({
      recoveryStatus: undefined,
      recoveryNeedsOwner: value === 'owner' ? '1' : undefined,
      recoverySucceeded: value === 'success' ? '1' : undefined,
      recoveryEffect: undefined,
      recoveryConclusion: undefined,
      recoveryPage: undefined,
    });
  }
  const openRecord = (item: RecoveryRecord) => (item.taskId ? onOpen(item.taskId) : onOpenRecord(item.recordId));
  const load = useCallback(
    () =>
      recoveryService.list({ spaceId, botId, env, status: taskStatus, needsOwner, succeeded, conclusion, effect, start, end, page, pageSize }),
    [spaceId, botId, env, taskStatus, needsOwner, succeeded, conclusion, effect, start, end, page, pageSize],
  );
  const result = useResource(load);
  const items = result.data?.items ?? [];

  return (
    <section aria-label="诊断自愈记录" className="min-w-0">
      <header className="mb-4 flex flex-wrap items-center gap-2">
        <h2 className="m-0 text-base font-semibold">诊断自愈记录</h2>
        <span className="text-xs text-muted-foreground">最新记录优先</span>
        <Button type="button" size="sm" className="ml-auto" onClick={() => setSettings(true)}>
          自愈设置
        </Button>
      </header>
      <Tabs value={category} onValueChange={selectCategory}>
        <div className="mb-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-divider">
          <TabsList
            aria-label="记录分类"
            className="gap-4 rounded-none bg-transparent p-0"
            onKeyDown={(event) => {
              if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
              const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
              const current = tabs.indexOf(document.activeElement as HTMLButtonElement);
              const next =
                event.key === 'Home'
                  ? 0
                  : event.key === 'End'
                  ? tabs.length - 1
                  : (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
              event.preventDefault();
              tabs[next]?.focus();
              tabs[next]?.click();
            }}
          >
            {(
              [
                ['all', '全部'],
                ['success', '自愈成功'],
                ['owner', '需要你处理'],
              ] as const
            ).map(([value, label]) => (
              <TabsTrigger
                key={value}
                id={`recovery-category-${value}`}
                value={value}
                aria-controls="recovery-record-panel"
                className="h-9 rounded-none border-b-2 border-transparent bg-transparent px-1 text-[13px] font-normal shadow-none data-[state=active]:border-primary data-[state=active]:font-medium data-[state=active]:text-primary"
              >
                {label}
              </TabsTrigger>
            ))}
          </TabsList>
          <div className="ml-auto flex flex-wrap items-center gap-2 pb-1">
            <RecoveryBotFilter
              spaceId={spaceId}
              label={filters.botName || botId}
              onSelect={(bot) =>
                setParams({
                  recoveryBot: bot?.botId,
                  recoveryEnv: bot?.env,
                  recoveryBotName: bot?.botName,
                  recoveryPage: undefined,
                })
              }
            />
            <Button
              type="button"
              size="sm"
              variant="ghost"
              leftIcon={<ListFilter size={14} />}
              className={hasFilters ? 'text-primary' : 'text-muted-foreground'}
              aria-expanded={filtersOpen}
              aria-controls="recovery-record-filters"
              onClick={() => setFiltersOpen((value) => !value)}
            >
              筛选
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              leftIcon={<RefreshCw size={14} />}
              disabled={result.loading}
              onClick={result.reload}
            >
              刷新
            </Button>
          </div>
        </div>
        {filtersOpen && (
          <RecoveryFilters
            values={{ status: taskStatus, conclusion, effect, startDate, endDate }}
            conclusions={result.data?.conclusions || []}
            setParams={setParams}
          />
        )}
        <TabsContent value={category} id="recovery-record-panel" aria-labelledby={`recovery-category-${category}`}>
          <ErrorBox message={result.error} retry={result.reload} />
          {result.loading ? (
            <TablePanel>
              <ListSkeleton widths={recoveryListWidths} ariaLabel="诊断自愈记录加载中" />
            </TablePanel>
          ) : (
            result.data &&
            (items.length ? (
              <div className="tc-recovery-list-layout">
                <TablePanel>
                  <div className="tc-recovery-list-table">
                    <DataTable
                      columns={recoveryRecordColumns}
                      rows={items}
                      getRowKey={(item) => item.recordId}
                      onRowClick={openRecord}
                      rowHeight="h-20"
                      ariaLabel="诊断自愈记录列表"
                      minWidth="min-w-[1240px]"
                    />
                  </div>
                  <div className="tc-recovery-list-cards">
                    <RecoveryCompactList items={items} onOpen={openRecord} />
                  </div>
                </TablePanel>
              </div>
            ) : (
              <TablePanel>
                <Empty
                  title={
                    result.data.total
                      ? '当前页没有记录'
                      : botId || taskStatus || needsOwner || succeeded || conclusion || effect || startDate || endDate
                      ? '没有符合条件的记录'
                      : '暂无诊断自愈记录'
                  }
                />
              </TablePanel>
            ))
          )}
          {result.data && (
            <Pagination
              current={page}
              pageSize={pageSize}
              total={result.data.total}
              layout="between"
              showQuickJumper
              showPageInfo
              className="mt-4"
              pageSizeOptions={pageSizes}
              onChange={(next) => setParams({ recoveryPage: String(next) })}
              onPageSizeChange={(next) => setParams({ recoveryPageSize: String(next), recoveryPage: undefined })}
            />
          )}
        </TabsContent>
      </Tabs>
      {settings && <RecoverySettings spaceId={spaceId} onClose={() => setSettings(false)} onChanged={result.reload} />}
    </section>
  );
}
