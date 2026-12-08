import { ProviderCatalogHint } from '@/components/BotWorkshop/ProviderCatalogHint';
import { useProviderCatalogSearch } from '@/components/BotWorkshop/ProviderCatalogSearch';
import {
  getConfiguredCodexProvider,
  getTemplateProviderId,
  groupModelsByProvider,
  type ProviderModelMetadata,
} from '@/utils/templateModelProviders';
import type { ReactNode } from 'react';

/** Display supplier subgroups without changing runtime selection or opaque model IDs. */
export function ProviderModelGroups<T extends ProviderModelMetadata & { id: string }>({
  models,
  renderModel,
}: {
  models: T[];
  renderModel: (model: T) => ReactNode;
}) {
  const { visible, search } = useProviderCatalogSearch(models);
  const showLabels = models.some((model) => !!getTemplateProviderId(model) || !!getConfiguredCodexProvider(model));
  return (
    <>
      {search}
      {groupModelsByProvider(visible).map((group) => (
        <div key={group.key}>
          {showLabels && (
            <ProviderCatalogHint label={group.label}>
              <div className="truncate px-3 py-1.5 text-xs font-medium text-muted-foreground bg-muted">
                {group.label}
              </div>
            </ProviderCatalogHint>
          )}
          {group.models.map(renderModel)}
        </div>
      ))}
    </>
  );
}
