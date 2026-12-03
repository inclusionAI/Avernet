import { agentCodingTemplateService } from '@/services/botWorkshop/agentCodingTemplateService';
import { recordUserConfigChanges } from '@/services/botWorkshop/configUserOverrides';

describe('template user override persistence', () => {
  it('does not mark form hydration but records an explicitly changed image', () => {
    const base = { image: 'official', envs: { A: '1' } };
    const baseline = { ...base, title: 'default' };
    const saved = recordUserConfigChanges(base, { ...baseline, image: 'custom' }, baseline);
    expect(saved.user_modified).toEqual({ fields: ['image'], envs: [] });
    expect(saved.envs.A).toBe('1');
  });
  it('create stores custom input provenance, not inherited defaults or metadata', () => {
    const template: any = {
      key: 'coding',
      versionId: 5,
      templateType: 'coding',
      config: { image: 'official', envs: {}, bot_template_config: { status: 'prod_released' } },
      fields: [
        { field_key: 'image', field_type: 'string' },
        { field_key: 'prompt', field_type: 'string', default_value: 'default' },
      ],
    };
    const saved = agentCodingTemplateService.toCreateFields(template, { image: 'custom', prompt: 'default' });
    expect(saved.engine_properties.template_config.user_modified).toEqual({ fields: ['image'], envs: [] });
    expect(saved.engine_properties.template_config.bot_template_config).toEqual(template.config.bot_template_config);
  });
});

  it('does not freeze values filled by the fixed application form on mount', () => {
    const template: any = { key: 'applicationCoding', versionId: '9', templateType: 'applicationCoding', fields: [], config: {} };
    const inherited = { is_hosted_24x7: 1, trigger_frequency: 'daily', concurrency_limit: 5 };
    const build = (edit: Record<string, unknown>) => agentCodingTemplateService.toCreateFields(template, { ...inherited, ...edit });
    expect(build({}).engine_properties.template_config.user_modified.fields).toEqual([]);
    expect(build({ is_hosted_24x7: 0 }).engine_properties.template_config.user_modified.fields).toEqual(['is_hosted_24x7']);
  });
