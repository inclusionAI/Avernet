import { Input } from '@/components/ui/Input';
import { Segmented } from '@/components/ui/Segmented';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import {
  DEFAULT_ROUTINE_CRON,
  isRoutineSchedulePreset,
  ROUTINE_SCHEDULE_PRESETS,
} from '@/services/botWorkshop/routineSchedule';
import { useState } from 'react';
import { RoutineCronPreview } from './RoutineCronPreview';

export function RoutineScheduleFields({
  cron,
  timezone,
  enabled,
  disabled,
  onChange,
}: {
  cron: string;
  timezone: string;
  enabled: boolean;
  disabled: boolean;
  onChange: (cron: string) => void;
}) {
  const [customCron, setCustomCron] = useState(!isRoutineSchedulePreset(cron));
  return (
    <div className="space-y-5">
      <p className="m-0 text-xs font-semibold tracking-wide text-muted-foreground">执行频率</p>
      <Segmented
        aria-label="执行频率输入方式"
        className="w-fit"
        value={customCron ? 'custom' : 'preset'}
        options={[
          { value: 'preset', label: '常用频率' },
          { value: 'custom', label: '自定义 Cron' },
        ]}
        onChange={(value) => {
          const next = value === 'custom';
          setCustomCron(next);
          if (!next && !isRoutineSchedulePreset(cron)) onChange(DEFAULT_ROUTINE_CRON);
        }}
      />
      {customCron ? (
        <div className="space-y-2">
          <Input
            aria-label="Cron 表达式"
            className="font-mono"
            value={cron}
            onChange={(e) => onChange(e.target.value)}
          />
          <p className="m-0 text-xs text-muted-foreground">依次为分钟、小时、日期、月份、星期，不支持秒。</p>
        </div>
      ) : (
        <Select value={cron} disabled={disabled} onValueChange={onChange}>
          <SelectTrigger aria-label="常用执行频率">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {ROUTINE_SCHEDULE_PRESETS.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      <RoutineCronPreview cron={cron} timezone={timezone} enabled={enabled} />
    </div>
  );
}
