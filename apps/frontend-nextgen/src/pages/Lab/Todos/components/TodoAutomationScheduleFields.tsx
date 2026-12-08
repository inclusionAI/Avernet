import { Input } from '@/components/ui/Input';
import { Segmented } from '@/components/ui/Segmented';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { RoutineCronPreview } from '@/pages/BotWorkshop/ScheduledTasks/RoutineCronPreview';
import { ROUTINE_SCHEDULE_PRESETS } from '@/services/botWorkshop/routineSchedule';

export type TodoAutomationScheduleMode = 'interval' | 'preset' | 'custom';

interface TodoAutomationScheduleFieldsProps {
  enabled: boolean;
  scheduleMode: TodoAutomationScheduleMode;
  onScheduleModeChange: (value: TodoAutomationScheduleMode) => void;
  triggerIntervalSeconds: string;
  onTriggerIntervalSecondsChange: (value: string) => void;
  cronExpression: string;
  onCronExpressionChange: (value: string) => void;
  timeoutSecs: string;
  onTimeoutSecsChange: (value: string) => void;
  canSelectPresetCron: boolean;
}

const CRON_TIMEZONE = 'Asia/Shanghai';

function isValidSecondsInput(value: string): boolean {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed >= 1 && parsed <= 86_400;
}

export function TodoAutomationScheduleFields({
  enabled,
  scheduleMode,
  onScheduleModeChange,
  triggerIntervalSeconds,
  onTriggerIntervalSecondsChange,
  cronExpression,
  onCronExpressionChange,
  timeoutSecs,
  onTimeoutSecsChange,
  canSelectPresetCron,
}: TodoAutomationScheduleFieldsProps) {
  const timeoutSeconds = Number(timeoutSecs);
  const intervalSeconds = Number(triggerIntervalSeconds);
  const timeoutValid = isValidSecondsInput(timeoutSecs);
  const intervalValid = isValidSecondsInput(triggerIntervalSeconds);

  return (
    <>
      <label className="block space-y-1.5 text-sm font-medium text-foreground">
        <span>超时时间（秒）</span>
        <Input
          aria-label="超时时间（秒）"
          type="number"
          min={1}
          max={86_400}
          value={timeoutSecs}
          onChange={(event) => onTimeoutSecsChange(event.target.value)}
        />
        {!timeoutValid ? (
          <span className="block text-xs font-normal text-destructive">请输入 1 到 86400 之间的整数。</span>
        ) : (
          <span className="block text-xs font-normal text-muted-foreground">
            单次自动导入执行的最长等待时间为 {timeoutSeconds} 秒。
          </span>
        )}
      </label>
      <div className="space-y-2 text-sm font-medium text-foreground">
        <span>执行频率</span>
        <Segmented
          aria-label="执行频率输入方式"
          className="w-fit"
          value={scheduleMode}
          options={[
            { value: 'interval', label: '固定间隔' },
            { value: 'preset', label: '常用频率' },
            { value: 'custom', label: '自定义 Cron' },
          ]}
          onChange={(value) => onScheduleModeChange(value as TodoAutomationScheduleMode)}
        />
        {scheduleMode === 'interval' ? (
          <label className="block space-y-1.5 text-xs font-normal text-muted-foreground">
            <span>执行间隔（秒）</span>
            <Input
              aria-label="执行间隔（秒）"
              type="number"
              min={1}
              max={86_400}
              value={triggerIntervalSeconds}
              onChange={(event) => onTriggerIntervalSecondsChange(event.target.value)}
            />
            {!intervalValid ? (
              <span className="block text-xs font-normal text-destructive">请输入 1 到 86400 之间的整数。</span>
            ) : (
              <span className="block text-xs font-normal text-muted-foreground">
                每 {intervalSeconds} 秒触发一次。
              </span>
            )}
          </label>
        ) : scheduleMode === 'preset' ? (
          <Select
            value={cronExpression}
            disabled={!canSelectPresetCron}
            onValueChange={onCronExpressionChange}
          >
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
        ) : (
          <label className="block space-y-1.5 text-xs font-normal text-muted-foreground">
            <span>Cron 表达式</span>
            <Input
              aria-label="Cron 表达式"
              className="font-mono"
              value={cronExpression}
              onChange={(event) => onCronExpressionChange(event.target.value)}
            />
            <span>依次为分钟、小时、日期、月份、星期，不支持秒。</span>
          </label>
        )}
        {scheduleMode !== 'interval' ? (
          <RoutineCronPreview cron={cronExpression} timezone={CRON_TIMEZONE} enabled={enabled} />
        ) : null}
      </div>
    </>
  );
}
