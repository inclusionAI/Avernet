import { AGENT_CONFIG_ENV_KEY, getAgentConfigFormValues } from './agentConfigEnv';

type Config = Record<string, any>;

const isRecord = (value: unknown): value is Config =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value);

const nonEmptyString = (value: unknown): string | undefined =>
  typeof value === 'string' && value.trim() ? value.trim() : undefined;

/** Read model/runtime from the outermost fields first, then legacy AGENT_CONFIG projections. */
function pickModelParts(...sources: unknown[]): Config {
  let model: string | undefined;
  let runtime: string | undefined;
  for (const source of sources) {
    if (!isRecord(source)) continue;
    model ??= nonEmptyString(source.model);
    runtime ??= nonEmptyString(source.runtime);
  }
  return {
    ...(model ? { model } : {}),
    ...(runtime ? { runtime } : {}),
  };
}

function stringifyAgentConfig(payload: Config): string {
  return JSON.stringify(payload)
    .replace(/`/g, () => '\\u0060')
    .replace(/\$/g, () => '\\u0024');
}

/**
 * Repairs historical `default_model: []` snapshots.
 *
 * Older template iterations treated `default_model` as an ordinary array field,
 * so a template without a declared model field could persist the root value as
 * `[]`. AgentCoding runtimes expect an object and fail on arrays. When the root
 * value is an array, rebuild it from the effective `model` / `runtime`;
 * otherwise use `{}`. The same repair is applied inside AGENT_CONFIG when that
 * derived projection still carries an array.
 *
 * Non-array values are returned untouched (and the original reference is kept)
 * so comparison-based restart flows do not submit unnecessary updates.
 */
export function normalizeDefaultModelConfig<T extends Config>(config: T): T {
  if (!isRecord(config)) return config;

  const form = getAgentConfigFormValues(config);
  const rootNeedsFix = Array.isArray(config.default_model);
  const formNeedsFix = isRecord(form) && Array.isArray(form.default_model);
  if (!rootNeedsFix && !formNeedsFix) return config;

  let next: Config = config;
  if (rootNeedsFix) {
    next = {
      ...next,
      default_model: {
        ...pickModelParts(config, config.default_model, form, isRecord(form) ? form.default_model : undefined),
      },
    };
  }
  if (formNeedsFix && isRecord(form)) {
    const envs = isRecord(next.envs) && !Array.isArray(next.envs) ? (next.envs as Config) : {};
    next = {
      ...next,
      envs: {
        ...envs,
        [AGENT_CONFIG_ENV_KEY]: stringifyAgentConfig({
          ...form,
          default_model: {
            ...pickModelParts(form, form.default_model, config, config.default_model),
          },
        }),
      },
    };
  }
  return next as T;
}
