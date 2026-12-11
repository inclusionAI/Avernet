import type { ModelOption } from './CodingModelData';

const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
const text = (value: unknown): string => (typeof value === 'string' ? value.trim() : '');

/** Creation-only catalog from the selected template; never copy credentials into UI options. */
export function getTemplateProviderModels(template: unknown): ModelOption[] {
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
        },
      ];
    });
  });
}
