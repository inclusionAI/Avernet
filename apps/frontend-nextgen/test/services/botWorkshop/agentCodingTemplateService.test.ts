import * as botTemplateController from '@/services/backendApi/bots/botTemplateController';
import { agentCodingTemplateService, supportsServiceBot } from '@/services/botWorkshop/agentCodingTemplateService';
import { afterEach, describe, expect, it, jest } from '@jest/globals';

const listTemplates = jest.spyOn(botTemplateController, 'listAgentCodingTemplates');

afterEach(() => {
  listTemplates.mockReset();
});

describe('agentCodingTemplateService', () => {
  it('不再前端写死应用 Bot，仅展示模板工厂返回的模板并去重', async () => {
    listTemplates.mockResolvedValue([
      {
        engine_type: 'claude_code',
        template_type: 'applicationCoding',
        template_config: {
          template_key: 'applicationCoding',
          template_version_id: 2800006,
          template_name: '应用 Bot',
          bot_template_config: {
            id: 2800006,
            template_key: 'applicationCoding',
            template_name: '应用 Bot',
            status: 'pre_published',
            template_category: 'official',
            custom_field_config: [],
          },
        },
      },
      {
        engine_type: 'claude_code',
        template_type: 'generalCC',
        template_config: {
          template_key: 'generalCC',
          template_version_id: 3000001,
          template_name: '大安全业务通用 Bot',
          support_engines: ['claude-code', 'codex', 'codefuse-codex', 'codefuse-antcc'],
          bot_template_config: {
            id: 3000001,
            template_key: 'generalCC',
            template_name: '大安全业务通用 Bot',
            status: 'online',
            template_category: 'official',
            custom_field_config: [],
          },
        },
      },
    ]);

    const templates = await agentCodingTemplateService.list();
    const applicationTemplates = templates.filter((item) => item.templateType === 'applicationCoding');

    // 不再内置 app_coding 应用 Bot
    expect(templates.find((item) => item.key === 'app_coding')).toBeUndefined();
    expect(applicationTemplates).toHaveLength(1);
    expect(applicationTemplates[0]).toEqual(
      expect.objectContaining({
        key: 'applicationCoding',
        versionId: '2800006',
        templateReleaseStage: 'whitelist',
      }),
    );
    expect(templates).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          key: 'generalCC',
          versionId: '3000001',
          templateType: 'generalCC',
          source: 'official',
          capabilityTags: expect.arrayContaining(['多引擎']),
        }),
      ]),
    );
  });

  it('模板按能力位判断，应用 Coding Bot 原生支持服务 Bot', () => {
    const template = (capabilities?: Record<string, unknown>) => ({
      key: 'architect',
      versionId: '2600004',
      name: '架构 Bot',
      engine: 'claude_code',
      source: 'official' as const,
      templateType: 'architect',
      fields: [],
      config: { capabilities },
      raw: {},
      capabilityTags: [],
    });

    expect(supportsServiceBot(template({ upgrade_service_bot: true }))).toBe(true);
    expect(supportsServiceBot(template({ upgrade_service_bot: false }))).toBe(false);
    expect(supportsServiceBot(template({ upgrade_service_bot: 'true' }))).toBe(false);
    expect(supportsServiceBot({ ...template({ upgrade_service_bot: true }), templateType: 'applicationCoding' })).toBe(
      true,
    );
    expect(supportsServiceBot({ ...template({ upgrade_service_bot: false }), templateType: 'applicationCoding' })).toBe(
      true,
    );
  });

  it('创建请求把默认模型字段摊平到 template_config 根字段', () => {
    const template = {
      key: 'generalCC',
      versionId: '3000001',
      name: '通用 Coding Bot',
      engine: 'claude_code',
      templateType: 'generalCC',
      source: 'official' as const,
      fields: [
        {
          field_key: 'default_model',
          field_name: '默认模型',
          field_type: 'string',
          required: true,
        },
      ],
      config: {
        support_engines: ['claude-code', 'codefuse-codex'],
        model: 'old-model',
        runtime: 'claude-code',
      },
      raw: {},
      capabilityTags: [],
    };

    const result = agentCodingTemplateService.toCreateFields(template, {
      default_model: { model: 'GLM-5.2', runtime: 'codefuse-codex' },
    });

    const templateConfig = result.engine_properties.template_config as Record<string, unknown>;
    const envs = templateConfig.envs as Record<string, string>;
    expect(templateConfig.model).toBe('GLM-5.2');
    expect(templateConfig.runtime).toBe('codefuse-codex');
    expect(templateConfig.default_model).toEqual({
      model: 'GLM-5.2',
      runtime: 'codefuse-codex',
    });
    expect(JSON.parse(envs.AGENT_CONFIG)).toEqual({
      default_model: { model: 'GLM-5.2', runtime: 'codefuse-codex' },
      model: 'GLM-5.2',
      runtime: 'codefuse-codex',
    });
  });

  it('创建请求修复历史模板里的 default_model 数组', () => {
    const template = {
      key: 'generalCC',
      versionId: '3000001',
      name: '通用 Coding Bot',
      engine: 'claude_code',
      templateType: 'generalCC',
      source: 'official' as const,
      fields: [
        {
          field_key: 'default_model',
          field_name: '默认模型',
          field_type: 'string',
        },
      ],
      config: {
        default_model: [],
        model: 'GLM-5.2',
        runtime: 'codefuse-codex',
        support_engines: ['claude-code', 'codefuse-codex'],
      },
      raw: {},
      capabilityTags: [],
    };

    expect(agentCodingTemplateService.getInitialValues(template).default_model).toEqual({
      model: 'GLM-5.2',
      runtime: 'codefuse-codex',
    });
    const result = agentCodingTemplateService.toCreateFields(template, {});
    const templateConfig = result.engine_properties.template_config as Record<string, unknown>;
    expect(templateConfig.default_model).toEqual({
      model: 'GLM-5.2',
      runtime: 'codefuse-codex',
    });
  });

  it('兼容模板工厂将服务能力放在 template_config.capabilities 下', () => {
    expect(
      supportsServiceBot({
        key: 'architect',
        versionId: '2600004',
        name: '架构 Bot',
        engine: 'claude_code',
        source: 'official',
        templateType: 'architect',
        fields: [],
        config: {},
        raw: {
          template_config: { capabilities: { upgrade_service_bot: true } },
        },
        capabilityTags: [],
      }),
    ).toBe(true);
  });
});
