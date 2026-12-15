/** Display metadata only. Model IDs, providers and runtimes remain opaque routing values. */
export interface CodingModelProvider {
  id?: string;
  provider?: string;
  runtime?: string | null;
  upstream_provider_id?: string;
  upstream_provider_name?: string;
  model_provider?: string;
}
const capitalize = (name: string) => name.trim().charAt(0).toUpperCase() + name.trim().slice(1);
const legacyThetaModels: Record<string, ReadonlySet<string>> = {
  codex: new Set(['GLM-5.2', 'DeepSeek-V4.1-Flash-1017', 'DeepSeek-V4-Pro', 'GLM-5.3', 'GLM-5.3-Flash', 'Kimi-K2.5']),
  pi: new Set(['GLM-5.2', 'DeepSeek-V4-Flash', 'DeepSeek-V4-Pro', 'Kimi-K2.5']),
  'deepseek-harness': new Set(['GLM-5.2', 'DeepSeek-V4-Flash', 'DeepSeek-V4-Pro']),
};
const isCodefuseProvider = (model: CodingModelProvider) =>
  ['codefuse-antcc', 'codefuse-codex'].includes(model.runtime || model.provider || '') ||
  model.provider?.toLowerCase() === 'codefuse';
const templateProviderId = (model: CodingModelProvider) =>
  /^codex\/provider\/([^/]+)\/.+$/.exec(model.id || '')?.[1] || '';

export function getModelProviderLabel(model: CodingModelProvider): string {
  const templateId = templateProviderId(model);
  if (templateId) return capitalize(model.upstream_provider_name || templateId);
  const runtime = model.runtime || model.provider || '';
  if (isCodefuseProvider(model)) return 'Codefuse';
  const upstream = model.upstream_provider_name?.trim() || model.upstream_provider_id?.trim();
  if (upstream) return /^(antchat|theta)$/i.test(upstream) ? 'Theta' : capitalize(upstream);
  if (runtime === 'codex' && model.model_provider?.trim()) return capitalize(model.model_provider);
  if (/^(antchat|theta)$/i.test(model.provider || '')) return 'Theta';
  if (legacyThetaModels[runtime] && (!model.provider || model.provider === runtime)) {
    const nativeId = runtime === 'codex' ? (model.id || '').replace(/^codex\//, '') : model.id || '';
    return legacyThetaModels[runtime].has(nativeId) ? 'Theta' : '未标注供应商';
  }
  return capitalize(model.provider || '未标注供应商');
}

export function groupModelsByProvider<T extends CodingModelProvider>(models: T[]) {
  const groups = new Map<string, { key: string; label: string; models: T[] }>();
  for (const model of models) {
    const templateId = templateProviderId(model);
    const label = getModelProviderLabel(model);
    const key = templateId
      ? `template:${templateId}`
      : isCodefuseProvider(model)
      ? 'codefuse'
      : label === 'Theta'
      ? 'theta'
      : model.upstream_provider_id?.trim() || model.model_provider?.trim() || label;
    const group = groups.get(key) || { key, label, models: [] };
    group.models.push(model);
    groups.set(key, group);
  }
  return [...groups.values()];
}
