import {
  getTemplateProviderId,
  groupModelsByProvider,
  type ProviderModelMetadata,
} from '@/utils/templateModelProviders';
import type { ReactNode } from 'react';

/** Provider subgroups inside an existing runtime group. Leaves legacy menus unchanged. */
export function ProviderModelGroups<T extends ProviderModelMetadata>({
  models,
  renderModel,
}: {
  models: T[];
  renderModel: (model: T) => ReactNode;
}) {
  const showLabels = models.some((model) => !!getTemplateProviderId(model));
  return (
    <>
      {groupModelsByProvider(models).map((group) => (
        <div key={group.key}>
          {showLabels && (
            <div className="px-3 py-1.5 text-xs font-medium text-muted-foreground bg-muted">{group.label}</div>
          )}
          {group.models.map(renderModel)}
        </div>
      ))}
    </>
  );
}
