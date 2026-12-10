import { getTemplateProviderModels } from '@/components/BotWorkshop/CreateBotModal/agentCoding/legacy/appcoding/templateProviderModels';

const template = {
  template_config: {
    bot_template_config: {
      ext_config: {
        model_providers: [
          {
            id: 'alpha',
            name: 'Alpha',
            api_key_ciphertext: 'not-public',
            models: [{ id: 'vendor/model', display_name: 'Model' }, { id: 'gpt-image-test' }],
          },
          { id: 'beta', name: 'Beta', models: [{ id: 'vendor/model' }] },
        ],
      },
    },
  },
};

it('projects only public model fields and keeps native slashes and supplier identity', () => {
  const models = getTemplateProviderModels(template);
  expect(models.map((model) => model.id)).toEqual([
    'codex/provider/alpha/vendor/model',
    'codex/provider/alpha/gpt-image-test',
    'codex/provider/beta/vendor/model',
  ]);
  expect(models[0]).toEqual({
    id: 'codex/provider/alpha/vendor/model',
    provider: 'codex',
    runtime: 'codex',
    provider_id: 'vendor/model',
    name: 'vendor/model',
    display_name: 'Model',
    upstream_provider_id: 'alpha',
    upstream_provider_name: 'Alpha',
  });
  expect(JSON.stringify(models)).not.toContain('not-public');
});

it('accepts selected-template DTOs and direct template config without reading credentials', () => {
  const bot = template.template_config.bot_template_config;
  expect(getTemplateProviderModels({ bot_template_config: bot })).toEqual(getTemplateProviderModels(template));
  expect(getTemplateProviderModels(bot)).toEqual(getTemplateProviderModels(template));
  expect(getTemplateProviderModels({})).toEqual([]);
  expect(getTemplateProviderModels({ ext_config: '{broken' })).toEqual([]);
});

it('ignores malformed entries, deduplicates full IDs and falls back to public IDs for missing labels', () => {
  const config = {
    ext_config: {
      model_providers: [
        null,
        { id: '../invalid', models: [{ id: 'x' }] },
        { id: 'empty', models: 'invalid' },
        { id: 'alpha', name: ' ', models: [null, { id: '' }, { id: ' native/model ' }, { id: 'native/model' }] },
      ],
    },
  };
  expect(getTemplateProviderModels(config)).toEqual([
    {
      id: 'codex/provider/alpha/native/model',
      provider: 'codex',
      runtime: 'codex',
      provider_id: 'native/model',
      name: 'native/model',
      display_name: 'native/model',
      upstream_provider_id: 'alpha',
      upstream_provider_name: 'alpha',
    },
  ]);
});
