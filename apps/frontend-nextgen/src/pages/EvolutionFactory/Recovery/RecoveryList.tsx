import { Button } from '@/components/ui/Button';
import { DataTable } from '@/components/ui/DataTable';
import { Empty } from '@/components/ui/Empty';
import { Input } from '@/components/ui/Input';
import { Pagination } from '@/components/ui/Pagination';
import { recoveryConclusion, recoveryEffectLabels, recoveryStatusLabels } from '@/domain/recovery/presentation';
import type { RecoveryRecord, RecoveryRecordStatus } from '@/domain/recovery/records';
import type { RecoveryEffect } from '@/domain/recovery/types';
import { recoveryService } from '@/services/recovery/recoveryService';
import { RefreshCw } from 'lucide-react';
import { useCallback } from 'react';
import { ErrorBox, FilterSelect, ListSkeleton, TablePanel, useResource } from '../shared';
import { RecoveryBotFilter, RecoverySettings } from './RecoveryBotOptions';
import { RecoveryCompactList, recoveryListWidths, recoveryRecordColumns } from './RecoveryListItems';

const pageSizes = [10, 20, 50];
const statuses = Object.entries({ not_needed: '无需自愈', not_created: '未创建自愈', ...recoveryStatusLabels }).map(
  ([value, label]) => ({ value, label }),
);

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
  if (statuses.some(({ value }) => value === status)) filters.status = status as RecoveryRecordStatus;
  const { botId, env, page, pageSize } = filters;
  const taskStatus = filters.status;
  const conclusion = params.get('recoveryConclusion') || undefined;
  const rawEffect = params.get('recoveryEffect') || '';
  const effect = rawEffect in recoveryEffectLabels ? (rawEffect as RecoveryEffect) : undefined;
  const startDate = params.get('recoveryStart') || '';
  const endDate = params.get('recoveryEnd') || '';
  const start = startDate ? String(Date.parse(`${startDate}T00:00:00+08:00`)) : 'all';
  const end = endDate ? String(Date.parse(`${endDate}T00:00:00+08:00`) + 86400000) : 'all';
  const openRecord = (item: RecoveryRecord) => (item.taskId ? onOpen(item.taskId) : onOpenRecord(item.recordId));
  const load = useCallback(
    () =>
      recoveryService.list({ spaceId, botId, env, status: taskStatus, conclusion, effect, start, end, page, pageSize }),
    [spaceId, botId, env, taskStatus, conclusion, effect, start, end, page, pageSize],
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
      <div className="mb-4 flex flex-wrap items-center gap-3">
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
        <FilterSelect
          label="诊断结论"
          value={conclusion || 'all'}
          onChange={(value) =>
            setParams({ recoveryConclusion: value === 'all' ? undefined : value, recoveryPage: undefined })
          }
          triggerClassName="h-8 w-full sm:w-[220px]"
          options={[
            { value: 'all', label: '全部诊断结论' },
            ...Array.from(new Set([...(result.data?.conclusions || []), ...(conclusion ? [conclusion] : [])])).map(
              (value) => ({ value, label: recoveryConclusion(value).label }),
            ),
          ]}
        />
        <FilterSelect
          label="自愈状态"
          value={taskStatus || 'all'}
          onChange={(value) =>
            setParams({ recoveryStatus: value === 'all' ? undefined : value, recoveryPage: undefined })
          }
          options={[{ value: 'all', label: '全部状态' }, ...statuses]}
        />
        <FilterSelect
          label="恢复结果"
          value={effect || 'all'}
          onChange={(value) =>
            setParams({ recoveryEffect: value === 'all' ? undefined : value, recoveryPage: undefined })
          }
          options={[
            { value: 'all', label: '全部恢复结果' },
            ...Object.entries(recoveryEffectLabels).map(([value, label]) => ({ value, label })),
          ]}
        />
        <label className="flex items-center gap-2 whitespace-nowrap text-xs text-muted-foreground">
          诊断时间
          <Input
            type="date"
            aria-label="诊断开始日期"
            className="w-32"
            value={startDate}
            max={endDate || undefined}
            onChange={(e) => setParams({ recoveryStart: e.target.value || undefined, recoveryPage: undefined })}
          />
          至
          <Input
            type="date"
            aria-label="诊断结束日期"
            className="w-32"
            value={endDate}
            min={startDate || undefined}
            onChange={(e) => setParams({ recoveryEnd: e.target.value || undefined, recoveryPage: undefined })}
          />
        </label>
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="ml-auto"
          leftIcon={<RefreshCw size={14} />}
          disabled={result.loading}
          onClick={result.reload}
        >
          刷新
        </Button>
      </div>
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
                  : botId || taskStatus || conclusion || effect || startDate || endDate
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
      {settings && <RecoverySettings spaceId={spaceId} onClose={() => setSettings(false)} onChanged={result.reload} />}
    </section>
  );
}
