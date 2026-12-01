import {
  getModelProviderLabel,
  getTemplateProviderId,
  getTemplateProviderModels,
  groupModelsByProvider,
  isSameSessionProvider,
} from '@/utils/templateModelProviders';

const template = {
  template_config: {
    bot_template_config: {
      ext_config: {
        model_providers: [
          {
            id: 'alpha',
            name: 'Alpha',
            api_key_ciphertext: 'must-not-project',
            models: [{ id: 'vendor/model', display_name: 'Model' }, { id: 'gpt-image-test' }],
          },
          { id: 'beta', name: 'Beta', models: [{ id: 'vendor/model' }] },
        ],
      },
    },
  },
};

describe('template provider model catalog', () => {
  it('projects public fields only, retains native slashes and image models', () => {
    const models = getTemplateProviderModels(template);
    expect(models.map((m) => m.id)).toEqual([
      'codex/provider/alpha/vendor/model',
      'codex/provider/alpha/gpt-image-test',
      'codex/provider/beta/vendor/model',
    ]);
    expect(models[0]).toMatchObject({ runtime: 'codex', upstream_provider_id: 'alpha', display_name: 'Model' });
    expect(JSON.stringify(models)).not.toContain('must-not-project');
    expect(models.every((m) => !('api_key_ciphertext' in m))).toBe(true);
  });
  it('supports direct template config and historical outer bot_template_config', () => {
    const bot = template.template_config.bot_template_config;
    expect(getTemplateProviderModels({ bot_template_config: bot })).toEqual(getTemplateProviderModels(template));
    expect(getTemplateProviderModels({ ext_config: bot.ext_config })).toEqual(getTemplateProviderModels(template));
    expect(getTemplateProviderModels({})).toEqual([]);
    expect(getTemplateProviderModels({ ext_config: '{broken' })).toEqual([]);
  });
  it('uses ID identity rather than native provider_id or colliding display names', () => {
    const models = getTemplateProviderModels(template);
    expect(groupModelsByProvider(models).map((g) => g.models.length)).toEqual([2, 1]);
    expect(getModelProviderLabel(models[0])).toBe('Alpha');
    expect(getTemplateProviderId({ id: models[0].id, provider_id: 'vendor/model' })).toBe('alpha');
    expect(getTemplateProviderId({ id: 'codex/provider/alpha/' })).toBe('');
  });
  it('locks custom-to-legacy and cross-provider changes, not legacy model changes', () => {
    const alpha = { id: 'codex/provider/alpha/vendor/model' };
    expect(isSameSessionProvider(alpha, { id: 'codex/provider/alpha/another' })).toBe(true);
    expect(isSameSessionProvider(alpha, { id: 'codex/provider/beta/vendor/model' })).toBe(false);
    expect(isSameSessionProvider(alpha, { id: 'codex/legacy' })).toBe(false);
    expect(isSameSessionProvider({ id: 'codex/legacy' }, alpha)).toBe(false);
    expect(isSameSessionProvider({ id: 'codex/one' }, { id: 'codex/two' })).toBe(true);
  });
});
