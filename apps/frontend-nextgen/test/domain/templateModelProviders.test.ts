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

describe('configured Codex supplier display', () => {
  const theta = {
    id: 'codex/GLM-5.2',
    provider: 'codex',
    runtime: 'codex',
    model_provider: 'theta',
  };

  it('shows the configured supplier without changing model identity or routing', () => {
    const original = { ...theta };
    expect(getModelProviderLabel(theta)).toBe('theta');
    expect(theta).toEqual(original);
  });

  it('keeps distinct configured suppliers separate even with the same display name', () => {
    const models = [
      { ...theta, upstream_provider_name: 'Shared supplier' },
      { ...theta, id: 'codex/other', model_provider: 'other', upstream_provider_name: 'Shared supplier' },
      { id: 'codex/default', provider: 'codex', runtime: 'codex' },
    ];
    const groups = groupModelsByProvider(models);
    expect(groups.map((group) => group.label)).toEqual(['Shared supplier', 'Shared supplier', 'codex']);
    expect(new Set(groups.map((group) => group.key)).size).toBe(3);
    expect(groups.flatMap((group) => group.models)).toEqual(models);
  });

  it('preserves the user-supplied template name and historical ID fallback', () => {
    const zhifu = { ...theta, id: 'codex/provider/zhifu/shared', model_provider: 'aix_template_zhifu' };
    expect(getModelProviderLabel({ ...zhifu, upstream_provider_name: 'My supplier' })).toBe('My supplier');
    expect(getModelProviderLabel(zhifu)).toBe('zhifu');
  });

  it.each(['codefuse-antcc', 'codefuse-codex'])(
    'does not replace %s with an internal Codex config name',
    (provider) => {
      const model = {
        ...theta,
        id: `${provider}/model`,
        provider,
        runtime: provider,
        model_provider: 'internal-config',
      };
      expect(getModelProviderLabel(model)).toBe(provider);
      expect(groupModelsByProvider([model])[0].label).toBe(provider);
      expect(getModelProviderLabel({ ...model, provider: 'codex' })).toBe('codex');
    },
  );

  it('retains legacy labels when supplier metadata is missing or belongs to another runtime', () => {
    expect(getModelProviderLabel({ id: 'codex/old', provider: 'codex' })).toBe('codex');
    expect(getModelProviderLabel({ ...theta, runtime: 'pi', provider: 'pi' })).toBe('pi');
    expect(getModelProviderLabel({ ...theta, model_provider: '   ' })).toBe('codex');
  });
});
