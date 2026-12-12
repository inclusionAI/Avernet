import { AGENT_CONFIG_ENV_KEY, getAgentConfigFormValues } from '@/services/botWorkshop/agentConfigEnv';
import { normalizeDefaultModelConfig } from '@/services/botWorkshop/defaultModelConfig';

describe('normalizeDefaultModelConfig', () => {
  it('keeps healthy and missing default_model values untouched', () => {
    const healthy = { default_model: { model: 'GLM-5.2', runtime: 'codex' } };
    const missing = { model: 'GLM-5.2', runtime: 'codex' };

    expect(normalizeDefaultModelConfig(healthy)).toBe(healthy);
    expect(normalizeDefaultModelConfig(missing)).toBe(missing);
  });

  it('rebuilds a historical array from the outermost model and runtime', () => {
    const config = {
      default_model: [],
      model: 'GLM-5.2',
      runtime: 'codefuse-codex',
      support_engines: ['claude-code', 'codex'],
    };

    expect(normalizeDefaultModelConfig(config)).toEqual({
      ...config,
      default_model: { model: 'GLM-5.2', runtime: 'codefuse-codex' },
    });
  });

  it('uses an empty object when no model or runtime can be recovered', () => {
    expect(normalizeDefaultModelConfig({ default_model: [] })).toEqual({ default_model: {} });
  });

  it('falls back to AGENT_CONFIG and repairs its projected default_model', () => {
    const config: Record<string, any> = {
      default_model: [],
      envs: {
        [AGENT_CONFIG_ENV_KEY]: JSON.stringify({
          default_model: [],
          model: 'env-model',
          runtime: 'env-runtime',
          note: 'price$`tick`',
        }),
      },
    };

    const result = normalizeDefaultModelConfig(config);
    expect(result.default_model).toEqual({ model: 'env-model', runtime: 'env-runtime' });
    expect(getAgentConfigFormValues(result)).toMatchObject({
      default_model: { model: 'env-model', runtime: 'env-runtime' },
      note: 'price$`tick`',
    });
    expect(result.envs?.[AGENT_CONFIG_ENV_KEY]).toContain('price\\u0024\\u0060tick\\u0060');
  });
});
