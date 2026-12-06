import {
  Button,
  Checkbox,
  Input,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui';
import type { ApprovalFilters } from '@/domain/approvalWorkbench';
import { Search, SlidersHorizontal } from 'lucide-react';
import { useState } from 'react';

interface FilterDraft {
  workflowId: string;
  inputKeyword: string;
  createdFrom: string;
  createdTo: string;
  empId: string;
}
const emptyDraft: FilterDraft = { workflowId: '', inputKeyword: '', createdFrom: '', createdTo: '', empId: '' };

export function ApprovalWorkbenchFilters({
  filters,
  setFilters,
  isAdmin,
  disabled,
  onChange,
}: {
  filters: ApprovalFilters;
  setFilters: (patch: Partial<ApprovalFilters>) => void;
  isAdmin: boolean;
  disabled: boolean;
  onChange: () => void;
}) {
  const [draft, setDraft] = useState<FilterDraft>(emptyDraft);
  const [adminMode, setAdminMode] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const patchDraft = (patch: Partial<FilterDraft>) => setDraft((current) => ({ ...current, ...patch }));
  const submit = () => {
    setError(null);
    const start = draft.createdFrom ? new Date(`${draft.createdFrom}T00:00:00`) : null;
    const end = draft.createdTo ? new Date(`${draft.createdTo}T00:00:00`) : null;
    if ((start && !Number.isFinite(start.getTime())) || (end && !Number.isFinite(end.getTime()))) {
      setError('请选择有效的创建日期。');
      return;
    }
    if (end) end.setDate(end.getDate() + 1);
    if (start && end && start >= end) {
      setError('开始日期不能晚于结束日期。');
      return;
    }
    const empId = isAdmin && adminMode ? draft.empId.trim() : '';
    setFilters({
      workflowId: draft.workflowId.trim() || undefined,
      inputKeyword: draft.inputKeyword || undefined,
      createdFrom: start ? start.getTime() / 1000 : undefined,
      createdTo: end ? end.getTime() / 1000 : undefined,
      empId: empId || undefined,
      scope: isAdmin && adminMode && !empId ? 'all' : undefined,
    });
    onChange();
  };
  const reset = () => {
    setDraft(emptyDraft);
    setError(null);
    setFilters({
      workflowId: undefined,
      inputKeyword: undefined,
      createdFrom: undefined,
      createdTo: undefined,
      empId: undefined,
      scope: isAdmin && adminMode ? 'all' : undefined,
    });
    onChange();
  };
  return (
    <form
      className="space-y-3 border-t border-border p-4"
      aria-label="审批查询筛选"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-1.5">
          <SlidersHorizontal className="size-3.5" aria-hidden />
          全局审批，不受当前工作流选择限制
        </span>
        {isAdmin && (
          <label className="inline-flex cursor-pointer items-center gap-2 text-foreground">
            <Checkbox
              checked={adminMode}
              disabled={disabled}
              onCheckedChange={(checked) => {
                setAdminMode(checked);
                patchDraft({ empId: '' });
                setFilters({ empId: undefined, scope: checked ? 'all' : undefined });
                onChange();
              }}
            />
            管理员查询
          </label>
        )}
      </div>
      <fieldset disabled={disabled} className="grid min-w-0 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <label className="space-y-1.5 text-xs text-muted-foreground">
          工作流 ID
          <Input
            value={draft.workflowId}
            maxLength={256}
            onChange={(event) => patchDraft({ workflowId: event.target.value })}
            placeholder="精确工作流 ID"
          />
        </label>
        <label className="space-y-1.5 text-xs text-muted-foreground">
          输入关键字
          <Input
            value={draft.inputKeyword}
            maxLength={256}
            onChange={(event) => patchDraft({ inputKeyword: event.target.value })}
            placeholder="仅搜索有权查看的输入"
          />
        </label>
        <label className="space-y-1.5 text-xs text-muted-foreground">
          创建开始日期
          <Input
            type="date"
            value={draft.createdFrom}
            max={draft.createdTo || undefined}
            onChange={(event) => patchDraft({ createdFrom: event.target.value })}
          />
        </label>
        <label className="space-y-1.5 text-xs text-muted-foreground">
          创建结束日期（含当天）
          <Input
            type="date"
            value={draft.createdTo}
            min={draft.createdFrom || undefined}
            onChange={(event) => patchDraft({ createdTo: event.target.value })}
          />
        </label>
        {isAdmin && adminMode && (
          <label className="space-y-1.5 text-xs text-muted-foreground">
            查询工号
            <Input
              value={draft.empId}
              maxLength={256}
              onChange={(event) => patchDraft({ empId: event.target.value })}
              placeholder="留空查询全部人员"
            />
          </label>
        )}
      </fieldset>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-xs text-muted-foreground">
          条件在点击查询后生效 · 日期按本地时区
          {filters.scope === 'all'
            ? ' · 已应用：全部人员'
            : filters.empId
            ? ` · 已应用：工号 ${filters.empId}`
            : ' · 已应用：本人'}
        </p>
        <div className="flex gap-2">
          <Button variant="ghost" size="sm" disabled={disabled} onClick={reset}>
            重置
          </Button>
          <Button type="submit" size="sm" disabled={disabled}>
            <Search className="size-3.5" aria-hidden />
            查询
          </Button>
        </div>
      </div>
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </form>
  );
}

export function ApprovalWorkbenchSelect({
  label,
  value,
  onChange,
  options,
  disabled,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: Array<{ value: string; label: string }>;
  disabled?: boolean;
}) {
  return (
    <Select value={value} onValueChange={onChange} disabled={disabled}>
      <SelectTrigger aria-label={label} className="w-auto min-w-28">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
