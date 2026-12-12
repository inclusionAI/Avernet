type TemplateConfig = Record<string, any>;

type Config = Record<string, any>;
export interface UserModifiedConfig {
  fields: string[];
  envs: string[];
}
const unsafe = new Set(['__proto__', 'prototype', 'constructor']);
/** Source identity, runtime projections and derived values cannot become user overrides. */
export const TEMPLATE_CONFIG_FIELDS = new Set([
  'template_key',
  'template_uid',
  'template_name',
  'template_version',
  'template_version_id',
  'template_snapshot_id',
  'resolved_at',
  'bot_template_config',
  'capabilities',
  'support_engines',
  'active_runtime_engine_type',
  'legacy_template_migration',
  'user_modified',
  'envs',
  'custom_field_values',
]);
const owns = (value: Config, key: string) => Object.prototype.hasOwnProperty.call(value, key);
const safe = (key: unknown): key is string => typeof key === 'string' && !!key && !unsafe.has(key);
const empty = (value: unknown) =>
  value === null ||
  value === undefined ||
  (typeof value === 'string' && !value.trim()) ||
  (Array.isArray(value) && value.length === 0) ||
  (typeof value === 'object' && !Array.isArray(value) && Object.keys(value || {}).length === 0);
const same = (left: unknown, right: unknown): boolean => {
  if (left === right) return true;
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
  if (Array.isArray(left) !== Array.isArray(right)) return false;
  const keys = Object.keys(left);
  return (
    keys.length === Object.keys(right).length &&
    keys.every((key) => owns(right, key) && same((left as Config)[key], (right as Config)[key]))
  );
};
export function getUserModified(config: Config): UserModifiedConfig {
  const raw = config.user_modified;
  const list = (value: unknown): string[] => (Array.isArray(value) ? [...new Set(value.filter(safe))] : []);
  return {
    fields: list(raw?.fields).filter((key) => !TEMPLATE_CONFIG_FIELDS.has(key)),
    envs: list(raw?.envs).filter((key) => key !== 'AGENT_CONFIG'),
  };
}

/** Compare to the displayed baseline, not raw server data: form hydration is not an edit.
 * Call only on an explicit Save. Omitted form fields must already be merged with saved data. */
export function recordUserConfigChanges(
  previous: TemplateConfig,
  next: TemplateConfig,
  baseline: TemplateConfig = previous,
): TemplateConfig {
  const result: TemplateConfig & { envs: Config } = {
    ...next,
    envs: { ...next.envs },
  };
  const modified = getUserModified(previous);
  const clearedFields: string[] = [];
  for (const [kind, oldValues, newValues] of [
    ['fields', baseline, result],
    ['envs', baseline.envs || {}, result.envs],
  ] as const) {
    const keys = new Set([...Object.keys(oldValues), ...Object.keys(newValues)]);
    const marked = new Set(modified[kind]);
    for (const key of keys) {
      if (
        !safe(key) ||
        (kind === 'fields' && TEMPLATE_CONFIG_FIELDS.has(key)) ||
        (kind === 'envs' && key === 'AGENT_CONFIG')
      )
        continue;
      if (same(oldValues[key], newValues[key])) continue;
      if (empty(newValues[key])) {
        delete newValues[key];
        marked.delete(key);
        if (kind === 'fields') clearedFields.push(key);
      } else marked.add(key);
    }
    modified[kind] = [...marked];
  }
  if (clearedFields.length && typeof result.envs.AGENT_CONFIG === 'string') {
    try {
      const form = JSON.parse(result.envs.AGENT_CONFIG);
      if (form && typeof form === 'object' && !Array.isArray(form)) {
        for (const key of clearedFields) delete form[key];
        result.envs.AGENT_CONFIG = JSON.stringify(form)
          .replace(/`/g, () => '\\u0060')
          .replace(/\$/g, () => '\\u0024');
      }
    } catch {
      /* Invalid historical AGENT_CONFIG is rebuilt by restart preparation. */
    }
  }
  result.user_modified = modified;
  // Preserve the old absent-env shape; explicit {} still represents a cleared map.
  const saved: TemplateConfig = result;
  if (!owns(next, 'envs') && Object.keys(result.envs).length === 0) delete saved.envs;
  return saved;
}

export function preserveUserConfig(current: TemplateConfig, merged: TemplateConfig): TemplateConfig {
  const result: TemplateConfig & { envs: Config } = {
    ...merged,
    envs: { ...merged.envs },
  };
  const modified = getUserModified(current);
  for (const key of modified.fields) {
    // Resource packages retain the CPU-max rule even when explicitly edited.
    if (key !== 'resource_spec' && owns(current, key)) result[key] = current[key];
  }
  for (const key of modified.envs) {
    if (owns(current.envs || {}, key)) result.envs![key] = current.envs![key];
  }
  if (current.user_modified) result.user_modified = modified;
  return result;
}
