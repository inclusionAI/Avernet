/** Public catalog metadata only. Never project provider credentials into UI options. */
export interface ProviderModelMetadata {
  id?: string;
  provider?: string;
  runtime?: string | null;
  provider_id?: string | null;
  upstream_provider_id?: string;
  upstream_provider_name?: string;
  model_provider?: string;
}

export function getTemplateProviderId(model?: ProviderModelMetadata | null): string {
  return /^codex\/provider\/([a-z][a-z0-9_-]{0,63})\/.+$/.exec(model?.id || '')?.[1] || '';
}

/** A provider-qualified model always belongs to this runtime; unqualified models retain legacy behavior. */
export function templateProviderRuntime(id?: string): 'codex' | undefined {
  return getTemplateProviderId({ id }) ? 'codex' : undefined;
}

/** Display only: CodeFuse and other runtimes must not inherit native Codex config names. */
export function getConfiguredCodexProvider(model: ProviderModelMetadata): string {
  return (model.runtime || model.provider) === 'codex' ? model.model_provider?.trim() || '' : '';
}

export function getModelProviderSourceLabel(model: ProviderModelMetadata): string {
  const id = getTemplateProviderId(model);
  if (id) return model.upstream_provider_name || id;
  const configured = getConfiguredCodexProvider(model);
  return configured ? model.upstream_provider_name || configured : '';
}

export function getModelProviderLabel(model: ProviderModelMetadata): string {
  return getModelProviderSourceLabel(model) || model.provider || 'Other';
}

/** Keep provider identity visible when different providers use the same model name. */
export function getProviderModelDisplayName(
  model: ProviderModelMetadata & {
    name?: string;
    display_name?: string;
    displayName?: string;
  },
): string {
  const name = model.displayName || model.display_name || model.name || model.id || '';
  return getTemplateProviderId(model) ? `${getModelProviderLabel(model)} / ${name}` : name;
}

/** Matches the runtime affinity contract; legacy runtime isolation stays with callers. */
export function isSameSessionProvider(
  bound: Pick<ProviderModelMetadata, 'id'>,
  candidate: Pick<ProviderModelMetadata, 'id'>,
): boolean {
  return getTemplateProviderId(bound) === getTemplateProviderId(candidate);
}

export function groupModelsByProvider<T extends ProviderModelMetadata>(
  models: T[],
): {
  key: string;
  label: string;
  models: T[];
}[] {
  const groups = new Map<string, { key: string; label: string; models: T[] }>();
  for (const model of models) {
    const id = getTemplateProviderId(model);
    const configured = getConfiguredCodexProvider(model);
    const key = id ? `template:${id}` : configured ? `configured:${configured}` : `legacy:${model.provider || 'Other'}`;
    const group = groups.get(key) || { key, label: getModelProviderLabel(model), models: [] };
    group.models.push(model);
    groups.set(key, group);
  }
  return Array.from(groups.values());
}

const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
const text = (value: unknown): string => (typeof value === 'string' ? value.trim() : '');

/** Accepts the available-template DTO or its template_config; never reads envs. */
export function getTemplateProviderModels(template: unknown) {
  const root = record(template);
  const config = record(root.template_config || root);
  const bot = record(root.bot_template_config || config.bot_template_config || config);
  const providers = record(bot.ext_config).model_providers;
  if (!Array.isArray(providers)) return [];
  const seen = new Set<string>();
  return providers.flatMap((raw) => {
    const provider = record(raw);
    const providerId = text(provider.id);
    if (!/^[a-z][a-z0-9_-]{0,63}$/.test(providerId) || !Array.isArray(provider.models)) return [];
    return provider.models.flatMap((rawModel) => {
      const model = record(rawModel);
      const nativeId = text(model.id);
      const id = `codex/provider/${providerId}/${nativeId}`;
      if (!nativeId || seen.has(id)) return [];
      seen.add(id);
      return [
        {
          id,
          provider: 'codex',
          runtime: 'codex',
          provider_id: nativeId,
          name: nativeId,
          display_name: text(model.display_name) || nativeId,
          upstream_provider_id: providerId,
          upstream_provider_name: text(provider.name) || providerId,
          model_provider: `aix_template_${providerId}`,
        },
      ];
    });
  });
}
