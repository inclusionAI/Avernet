import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import type { BotEditorModel } from '@/domain/botEditor';
import { getProviderModelDisplayName, groupModelsByProvider } from '@/utils/templateModelProviders';

export function RoutineModelSelect({
  models,
  model,
  runtime,
  loading,
  allowDefaultModel,
  onChange,
}: {
  models: BotEditorModel[];
  model?: string;
  runtime?: string;
  loading: boolean;
  allowDefaultModel: boolean;
  onChange: (model?: string, runtime?: string) => void;
}) {
  // Include runtime in the option key: some legacy catalogs reuse model IDs across engines.
  const optionKey = (item: BotEditorModel) => JSON.stringify([item.runtime || '', item.id]);
  const selected = models.find((item) => item.id === model && (!runtime || item.runtime === runtime));
  const runtimeGroups = new Map<string, BotEditorModel[]>();
  for (const item of models) {
    const key = item.runtime || '';
    runtimeGroups.set(key, [...(runtimeGroups.get(key) || []), item]);
  }
  return (
    <Select
      value={selected ? optionKey(selected) : model || '__bot_default__'}
      disabled={loading}
      onValueChange={(value) => {
        if (value === '__bot_default__') return onChange(undefined, undefined);
        const item = models.find((candidate) => optionKey(candidate) === value);
        if (item) onChange(item.id, item.runtime);
      }}
    >
      <SelectTrigger className="mt-1" aria-label="执行模型">
        <SelectValue placeholder="选择模型" />
      </SelectTrigger>
      <SelectContent>
        {allowDefaultModel && <SelectItem value="__bot_default__">跟随 Bot 默认模型</SelectItem>}
        {model && !selected && (
          <SelectItem value={model} disabled>
            {model}（当前不可用）
          </SelectItem>
        )}
        {Array.from(runtimeGroups, ([key, items]) => (
          <SelectGroup key={key}>
            {key && <div className="px-2 py-1 text-xs font-medium text-muted-foreground">{key}</div>}
            {groupModelsByProvider(items).map((group) => (
              <SelectGroup key={group.key}>
                <div className="px-2 py-1 text-xs text-muted-foreground">{group.label}</div>
                {group.models.map((item) => (
                  <SelectItem key={optionKey(item)} value={optionKey(item)}>
                    {getProviderModelDisplayName(item)}
                  </SelectItem>
                ))}
              </SelectGroup>
            ))}
          </SelectGroup>
        ))}
      </SelectContent>
    </Select>
  );
}
