import { Input } from '@/components/ui/Input';
import { recoveryConclusion, recoveryEffectLabels, recoveryStatusLabels } from '@/domain/recovery/presentation';
import type { RecoveryRecordFilters } from '@/domain/recovery/records';
import { FilterSelect } from '../shared';

export const recoveryRecordStatuses = Object.entries({
  not_needed: '无需自愈',
  not_created: '未创建自愈',
  ...recoveryStatusLabels,
}).map(([value, label]) => ({ value, label }));

export function RecoveryFilters({
  values,
  conclusions,
  setParams,
}: {
  values: Pick<RecoveryRecordFilters, 'status' | 'conclusion' | 'effect'> & { startDate: string; endDate: string };
  conclusions: string[];
  setParams(values: Record<string, string | undefined>): void;
}) {
  const { conclusion, status: taskStatus, effect, startDate, endDate } = values;
  return (
    <div
      id="recovery-record-filters"
      role="region"
      aria-label="详细筛选"
      className="mb-4 flex flex-wrap items-center gap-3 rounded-md border border-border bg-muted/30 p-3"
    >
      <FilterSelect
        label="诊断结论"
        value={conclusion || 'all'}
        onChange={(value) =>
          setParams({ recoveryConclusion: value === 'all' ? undefined : value, recoveryPage: undefined })
        }
        triggerClassName="h-8 w-full sm:w-[220px]"
        options={[
          { value: 'all', label: '全部诊断结论' },
          ...Array.from(new Set([...conclusions, ...(conclusion ? [conclusion] : [])])).map((value) => ({
            value,
            label: recoveryConclusion(value).label,
          })),
        ]}
      />
      <FilterSelect
        label="自愈状态"
        value={taskStatus || 'all'}
        onChange={(value) =>
          setParams({
            recoveryStatus: value === 'all' ? undefined : value,
            recoveryPage: undefined,
          })
        }
        options={[{ value: 'all', label: '全部状态' }, ...recoveryRecordStatuses]}
      />
      <FilterSelect
        label="恢复结果"
        value={effect || 'all'}
        onChange={(value) =>
          setParams({
            recoveryEffect: value === 'all' ? undefined : value,
            recoveryPage: undefined,
          })
        }
        options={[
          { value: 'all', label: '全部恢复结果' },
          ...Object.entries(recoveryEffectLabels).map(([value, label]) => ({ value, label })),
        ]}
      />
      <label className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span className="w-full sm:w-auto">诊断时间</span>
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
    </div>
  );
}
