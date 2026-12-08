import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { managementEvents } from '@/domain/taskEscortParity/management';
import type { ManagementEventOptions } from '@/domain/taskEscortParity/managementTypes';

const booleanFields = [
  ['includeRunLink', '包含运行链接'],
  ['includeNodeOutput', '包含节点输出'],
  ['includeFinalOutput', '包含最终总结输出'],
] as const;
const numberFields = [
  ['maxOutputFields', '最大输出字段数'],
  ['maxOutputValueLen', '字段值长度上限'],
] as const;

export function ManagementNotificationEventOptions({
  events,
  options,
  onChange,
}: {
  events: string[];
  options: Record<string, ManagementEventOptions>;
  onChange: (options: Record<string, ManagementEventOptions>) => void;
}) {
  function reset(event: string) {
    const next = { ...options };
    delete next[event];
    onChange(next);
  }
  function update<K extends keyof ManagementEventOptions>(event: string, key: K, value: ManagementEventOptions[K]) {
    const next = { ...options[event] };
    if (value === undefined) delete next[key];
    else next[key] = value;
    if (Object.keys(next).length) onChange({ ...options, [event]: next });
    else reset(event);
  }
  return (
    <section aria-label="事件消息配置" className="space-y-3">
      <h4 className="font-medium">事件消息配置</h4>
      {Array.from(new Set([...events, ...Object.keys(options)])).map((event) => {
        const option = options[event] ?? {};
        const label = managementEvents[event] ?? event;
        return (
          <section
            key={event}
            aria-label={`${label}消息配置`}
            className="space-y-3 rounded-lg border border-border bg-muted/20 p-3"
          >
            <div className="flex items-center justify-between gap-2">
              <h5 className="font-medium">{label}</h5>
              <Button size="sm" variant="outline" onClick={() => reset(event)}>
                恢复默认
              </Button>
            </div>
            <label className="block space-y-1">
              <span>自定义标题</span>
              <Input
                value={option.title ?? ''}
                placeholder="留空使用默认标题"
                onChange={(e) => update(event, 'title', e.target.value || undefined)}
              />
            </label>
            <div className="grid gap-2 sm:grid-cols-2">
              {booleanFields.map(([key, title]) => {
                const booleanValue = option[key] === undefined ? 'default' : String(option[key]);
                return (
                  <label key={key} className="space-y-1">
                    <span>{title}</span>
                    <Select
                      value={booleanValue}
                      onValueChange={(value) => update(event, key, value === 'default' ? undefined : value === 'true')}
                    >
                      <SelectTrigger aria-label={title} className="h-8">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="default">默认</SelectItem>
                        <SelectItem value="true">是</SelectItem>
                        <SelectItem value="false">否</SelectItem>
                      </SelectContent>
                    </Select>
                  </label>
                );
              })}
              {numberFields.map(([key, title]) => (
                <label key={key} className="space-y-1">
                  <span>{title}</span>
                  <Input
                    type="number"
                    min={0}
                    step={1}
                    placeholder="默认"
                    value={option[key] ?? ''}
                    onChange={(e) => update(event, key, e.target.value === '' ? undefined : e.target.valueAsNumber)}
                  />
                </label>
              ))}
            </div>
          </section>
        );
      })}
    </section>
  );
}
