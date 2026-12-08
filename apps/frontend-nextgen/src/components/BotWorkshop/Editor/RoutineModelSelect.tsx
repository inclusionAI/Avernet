import { ProviderCatalogHint } from '@/components/BotWorkshop/ProviderCatalogHint';
import { useProviderCatalogSearch } from '@/components/BotWorkshop/ProviderCatalogSearch';
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import type { BotEditorModel } from '@/domain/botEditor';
import { getProviderModelDisplayName, groupModelsByProvider } from '@/utils/templateModelProviders';

export function RoutineModelSelect({
  models,
  model,
  runtime,
  loading,
  requireRuntime = false,
  allowDefaultModel,
  onChange,
}: {
  models: BotEditorModel[];
  model?: string;
  runtime?: string;
  loading: boolean;
  requireRuntime?: boolean;
  allowDefaultModel: boolean;
  onChange: (model?: string, runtime?: string) => void;
}) {
  // Include runtime in the option key: some legacy catalogs reuse model IDs across engines.
  const optionKey = (item: BotEditorModel) => JSON.stringify([item.runtime || '', item.id]);
  const selected = models.find((item) => item.id === model && (!runtime || item.runtime === runtime));
  const { visible, search } = useProviderCatalogSearch(models);
  const runtimeGroups = new Map<string, BotEditorModel[]>();
  for (const item of visible) {
    const key = item.runtime || '';
    const group = runtimeGroups.get(key) || [];
    group.push(item);
    runtimeGroups.set(key, group);
  }
  return (
    <>
      {' '}
      {search}
      <Select
        value={selected ? optionKey(selected) : model || '__bot_default__'}
        disabled={loading}
        onValueChange={(value) => {
          if (value === '__bot_default__') return onChange(undefined, undefined);
          const item = models.find((candidate) => optionKey(candidate) === value);
          if (item) onChange(item.id, item.runtime);
        }}
      >
        <ProviderCatalogHint label={selected ? getProviderModelDisplayName(selected) : '选择模型'}>
          <SelectTrigger className="mt-1" aria-label="执行模型">
            <SelectValue placeholder="选择模型">
              {selected ? getProviderModelDisplayName(selected) : undefined}
            </SelectValue>
          </SelectTrigger>
        </ProviderCatalogHint>
        <SelectContent className="w-[var(--radix-select-trigger-width)] min-w-0 max-w-[calc(100vw-1rem)]">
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
                    <ProviderCatalogHint
                      key={optionKey(item)}
                      label={`${getProviderModelDisplayName(item)} · ${item.id}`}
                    >
                      <SelectItem
                        value={optionKey(item)}
                        className="[&>span:last-child]:min-w-0 [&>span:last-child]:flex-1"
                        disabled={requireRuntime && !item.runtime}
                      >
                        <span className="block truncate">{getProviderModelDisplayName(item)}</span>
                      </SelectItem>
                    </ProviderCatalogHint>
                  ))}
                </SelectGroup>
              ))}
            </SelectGroup>
          ))}
        </SelectContent>
      </Select>
    </>
  );
}
