import { Input } from '@/components/ui/Input';
import { getTemplateProviderId } from '@/utils/templateModelProviders';
import { useState } from 'react';

interface SearchableModel {
  id: string;
  name?: string;
  display_name?: string;
  displayName?: string;
  upstream_provider_name?: string;
}

/** Keep filtering presentation-only: selections always reference the original model and runtime. */
export function useProviderCatalogSearch<T extends SearchableModel>(models: T[]) {
  const [query, setQuery] = useState('');
  const enabled = models.some((model) => getTemplateProviderId(model));
  const needle = enabled ? query.trim().toLowerCase() : '';
  const visible = needle
    ? models.filter((m) =>
        [m.id, m.name, m.display_name, m.displayName, m.upstream_provider_name].some((value) =>
          value?.toLowerCase().includes(needle),
        ),
      )
    : models;
  const search = enabled && (
    <div className="sticky top-0 z-10 bg-background p-1">
      <Input
        type="search"
        aria-label="搜索模型名称或 ID"
        placeholder="搜索模型名称或 ID"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {visible.length === 0 && (
        <span role="status" className="text-xs text-muted-foreground">
          没有匹配的模型
        </span>
      )}
    </div>
  );
  return { visible, search };
}
