import { Checkbox } from '@/components/ui/Checkbox';
import { Input } from '@/components/ui/Input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/Popover';
import type { TodoOwner } from '@/domain/todos/models';
import { ChevronDown, Search } from 'lucide-react';
import { useMemo, useState } from 'react';
import type { ChangeEvent } from 'react';

interface TodoOwnerFilterProps {
  values: string[];
  options: TodoOwner[];
  onChange: (values: string[]) => void;
}

/** 待办负责人多选筛选：选项与列表负责人列共用 ownerNameMap 口径。 */
export function TodoOwnerFilter({ values, options, onChange }: TodoOwnerFilterProps) {
  const [open, setOpen] = useState(false);
  const [keyword, setKeyword] = useState('');
  const selected = useMemo(() => new Set(values), [values]);
  const normalizedKeyword = keyword.trim().toLowerCase();
  const visibleOptions = useMemo(
    () =>
      options.filter((owner) =>
        normalizedKeyword
          ? (owner.userName || owner.userId).toLowerCase().includes(normalizedKeyword)
          : true,
      ),
    [normalizedKeyword, options],
  );
  const selectedNames = options
    .filter((owner) => selected.has(owner.userId))
    .map((owner) => owner.userName || owner.userId);
  const triggerLabel =
    values.length === 0
      ? '全部负责人'
      : values.length === 1
        ? (selectedNames[0] ?? values[0])
        : `已选 ${values.length} 位负责人`;

  const toggle = (userId: string) => {
    onChange(
      selected.has(userId)
        ? values.filter((value) => value !== userId)
        : [...values, userId],
    );
  };

  return (
    <div className="flex min-w-0 items-center gap-2">
      <span className="shrink-0 text-xs font-medium text-muted-foreground">负责人</span>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            role="combobox"
            aria-label="负责人"
            aria-expanded={open}
            aria-haspopup="listbox"
            className="flex h-8 w-40 min-w-0 items-center justify-between gap-2 rounded-lg border border-input bg-background px-3 text-xs text-foreground shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]/30"
          >
            <span className="truncate">{triggerLabel}</span>
            <ChevronDown className="size-3.5 shrink-0 opacity-50" aria-hidden />
          </button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-64 space-y-2 p-3">
          <div className="relative">
            <Search
              className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
              aria-hidden
            />
            <Input
              value={keyword}
              onChange={(event: ChangeEvent<HTMLInputElement>) =>
                setKeyword(event.target.value)
              }
              placeholder="搜索负责人"
              aria-label="搜索负责人"
              className="h-8 rounded-lg pl-8 text-xs"
            />
          </div>
          <button
            type="button"
            onClick={() => onChange([])}
            className="w-full rounded px-2 py-1.5 text-left text-xs text-muted-foreground hover:bg-muted"
          >
            全部负责人
          </button>
          <div role="group" aria-label="负责人选项" className="max-h-60 space-y-0.5 overflow-y-auto">
            {visibleOptions.map((owner) => (
              <label
                key={owner.userId}
                className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-xs hover:bg-muted"
              >
                <Checkbox
                  checked={selected.has(owner.userId)}
                  onCheckedChange={() => toggle(owner.userId)}
                  aria-label={`选择负责人 ${owner.userName || owner.userId}`}
                />
                <span className="truncate">{owner.userName || owner.userId}</span>
              </label>
            ))}
            {visibleOptions.length === 0 ? (
              <div className="px-2 py-3 text-xs text-muted-foreground">没有匹配的负责人</div>
            ) : null}
          </div>
        </PopoverContent>
      </Popover>
    </div>
  );
}
