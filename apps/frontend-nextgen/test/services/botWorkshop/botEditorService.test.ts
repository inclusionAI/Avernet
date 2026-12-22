import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { clearCdnConfig, getLibraryCdn } from '@/services/bcs/libraryCdnInjector';
import { botEditorService } from '@/services/botWorkshop/botEditorService';

jest.mock('@/services/backendApi/bots/botEditorController', () => ({
  botEditorController: {
    listSkills: jest.fn(),
    listSkillSetResources: jest.fn(),
    listBotMcps: jest.fn(),
    listMcpServers: jest.fn(),
    searchMarketMcpServers: jest.fn(),
    listRepositorySkills: jest.fn(),
    listSkillCenterSkills: jest.fn(),
    listConsumableSpaceSkills: jest.fn(),
    createSkillCenterReferences: jest.fn(),
    listSkillCenterReferences: jest.fn(),
    listResources: jest.fn(),
    searchResources: jest.fn(),
    previewResource: jest.fn(),
    downloadResource: jest.fn(),
    downloadResourceDirectory: jest.fn(),
    listRenderScreens: jest.fn(),
    listRoutines: jest.fn(),
    getEngineConfig: jest.fn(),
    getEngineDefaultConfig: jest.fn(),
    getEngineStatus: jest.fn(),
    getApprovalConfig: jest.fn(),
    listSkillSetSkills: jest.fn(),
    getMcpPermission: jest.fn(),
    setSkillSetMcp: jest.fn(),
    uploadSkillFolder: jest.fn(),
    getCallerContext: jest.fn(),
    updateMcpCallType: jest.fn(),
    createSkillSet: jest.fn(),
    setSkillSetActive: jest.fn(),
    createRoutine: jest.fn(),
    listModels: jest.fn(),
  },
}));

const controller = botEditorController as jest.Mocked<typeof botEditorController>;

beforeEach(() => {
  jest.clearAllMocks();
  clearCdnConfig();
  controller.listSkills.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.listSkillSetResources.mockResolvedValue({
    data: [{ id: '600005', name: '默认能力集', is_default: true, is_active: true, mcps: [], clis: [] }],
  });
  controller.listBotMcps.mockResolvedValue({ data: [] });
  controller.listMcpServers.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.searchMarketMcpServers.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.listRepositorySkills.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.listSkillCenterSkills.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.listConsumableSpaceSkills.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.listResources.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.searchResources.mockResolvedValue({ data: { items: [], truncated: false } });
  controller.listRenderScreens.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.listRoutines.mockResolvedValue({ data: { total: 0, items: [] } });
  controller.getEngineConfig.mockResolvedValue({ data: {} });
  controller.getEngineStatus.mockResolvedValue({ data: { engine: 'openclaw', active_connections: 0, running: false } });
  controller.listSkillSetSkills.mockRejectedValue(new Error('404 Not found'));
});

it('目录列表兼容仅返回叶子名并生成完整工作区路径', async () => {
  controller.listResources.mockResolvedValue({
    data: { total: 1, items: [{ path: 'README.md', absolute_path: '/home/admin/workspace/docs/spec/README.md', name: 'README.md', type: 'file', size: 3 }] },
  });

  const items = await botEditorService.listResources('bot-1', 'docs/spec');

  expect(items[0]).toEqual(expect.objectContaining({
    path: 'docs/spec/README.md',
    absolutePath: '/home/admin/workspace/docs/spec/README.md',
    parentPath: 'docs/spec',
  }));
});

it('搜索文件保留服务端返回的完整工作区路径', async () => {
  controller.searchResources.mockResolvedValue({
    data: { items: [{ path: 'docs/spec/README.md', name: 'README.md', type: 'file', size: 3 }], truncated: false },
  });

  const result = await botEditorService.searchResources('bot-1', 'readme', 'owner-1');

  expect(controller.searchResources).toHaveBeenCalledWith('bot-1', 'readme', 'owner-1', undefined);
  expect(result.items[0]?.path).toBe('docs/spec/README.md');
});

it('聚合加载能力集 MCP 和 CLI，仅对缺失的 Skill 关系补充查询', async () => {
  controller.listSkillSetResources.mockResolvedValue({
    data: [
      {
        id: '600005',
        name: '默认能力集',
        is_default: true,
        is_active: true,
        mcps: [{ server_code: 'mcp.weather', name: '天气 MCP' }],
        clis: [{ cli_code: 'claude', name: 'Claude CLI' }],
      },
    ],
  });
  controller.listSkillSetSkills.mockResolvedValue({
    data: [{ skill_id: 'skill-1', name: '代码 Skill' }],
  });

  const result = await botEditorService.load('20260806_wg6wkrk4');

  expect(result.skillSets).toEqual([
    expect.objectContaining({
      id: '600005',
      skills: [expect.objectContaining({ id: 'skill-1' })],
      mcps: [expect.objectContaining({ serverCode: 'mcp.weather' })],
      clis: [expect.objectContaining({ code: 'claude' })],
    }),
  ]);
  expect(controller.listSkillSetResources).toHaveBeenCalledTimes(1);
  expect(controller.listSkillSetSkills).toHaveBeenCalledTimes(1);
  expect(result.errors).toBe(0);
});

it('Skill 子资源失败时仍保留聚合接口返回的能力集、MCP 和 CLI', async () => {
  const result = await botEditorService.load('20260806_wg6wkrk4');

  expect(result.skillSets).toEqual([expect.objectContaining({ id: '600005', skills: [], mcps: [], clis: [] })]);
  expect(result.errors).toBe(1);
});

it('首屏不加载市场候选，用户打开添加能力时再一次性加载', async () => {
  controller.listSkillSetSkills.mockResolvedValue({ data: [] });

  await botEditorService.load('bot-1');

  expect(controller.searchMarketMcpServers).not.toHaveBeenCalled();
  expect(controller.listRepositorySkills).not.toHaveBeenCalled();
  expect(controller.listConsumableSpaceSkills).not.toHaveBeenCalled();
  expect(controller.getEngineConfig).not.toHaveBeenCalled();

  await botEditorService.loadCapabilityCandidates('bot-1', '12', 'skill');

  expect(controller.listBotMcps).toHaveBeenCalledTimes(1);
  expect(controller.searchMarketMcpServers).not.toHaveBeenCalled();
  expect(controller.listRepositorySkills).toHaveBeenCalledTimes(1);
  expect(controller.listSkillCenterSkills).not.toHaveBeenCalled();
  expect(controller.listConsumableSpaceSkills).toHaveBeenCalledWith('12', 1, 100);
});

it('工坊可消费 Skill 超过单页时加载全部分页', async () => {
  const firstPage = Array.from({ length: 100 }, (_, index) => ({
    skill_id: `space-${index + 1}`,
    name: `Skill ${index + 1}`,
    latest_published_version: { version: 1 },
  }));
  controller.listConsumableSpaceSkills
    .mockResolvedValueOnce({ data: { total: 101, items: firstPage } })
    .mockResolvedValueOnce({
      data: {
        total: 101,
        items: [{ skill_id: 'space-101', name: 'Skill 101', latest_published_version: { version: 1 } }],
      },
    });

  const result = await botEditorService.loadCapabilityCandidates('bot-1', '12', 'skill');

  expect(controller.listConsumableSpaceSkills).toHaveBeenNthCalledWith(1, '12', 1, 100);
  expect(controller.listConsumableSpaceSkills).toHaveBeenNthCalledWith(2, '12', 2, 100);
  expect(result.workshopSkills).toHaveLength(101);
});

it('按 SkillCenter、TeamClaw 和工坊可消费接口分类候选 Skill', async () => {
  controller.listRepositorySkills.mockResolvedValue({
    data: { total: 1, items: [{ skill_id: 'repo-1', name: 'TeamClaw Skill' }] },
  });
  controller.listSkillCenterSkills.mockResolvedValue({
    data: { total: 1, items: [{ skillCode: 'sc-1', skillName: 'SkillCenter Skill', latestVersionNumber: 3 }] },
  });
  controller.listConsumableSpaceSkills.mockResolvedValue({
    data: {
      total: 1,
      items: [{ skill_id: 'space-1', name: '工坊 Skill', latest_published_version: { version: 2 } }],
    },
  });

  const result = await botEditorService.loadCapabilityCandidates('bot-1', '12', 'skill');

  expect(result.marketSkills).toEqual([expect.objectContaining({ id: 'repo-1', source: 'teamclaw-market' })]);
  expect((await botEditorService.searchSkillCenterSkills('', 1)).items).toEqual([
    expect.objectContaining({ id: 'sc-1', source: 'skillcenter-market', version: '3' }),
  ]);
  expect(result.workshopSkills).toEqual([
    expect.objectContaining({ id: 'space-1', source: 'workshop', version: 'V2' }),
  ]);
});

it('SkillCenter 接口的 isOfficial/isRecommended/tagList additive 字段透传 BotEditorSkill 卡片徽标', async () => {
  controller.listSkillCenterSkills.mockResolvedValue({
    data: {
      total: 1,
      items: [
        {
          skillCode: 'sc-2',
          skillName: '官方推荐 Skill',
          latestVersionNumber: '2.1',
          isOfficial: true,
          isRecommended: true,
          tagList: ['数据分析', '内部共创'],
          iconUrl: 'https://example/skill-icon.png',
        },
      ],
    },
  });

  const { items } = await botEditorService.searchSkillCenterSkills('', 1);
  expect(items).toEqual([
    expect.objectContaining({
      id: 'sc-2',
      name: '官方推荐 Skill',
      version: '2.1',
      source: 'skillcenter-market',
      isOfficial: true,
      isRecommended: true,
      tags: ['数据分析', '内部共创'],
      iconUrl: 'https://example/skill-icon.png',
    }),
  ]);
});

it('SkillCenter 接口的 isOfficial/isRecommended 为 null 或 falsy 时不渲染徽标且 tagList 缺省空数组', async () => {
  controller.listSkillCenterSkills.mockResolvedValue({
    data: { total: 1, items: [{ skillCode: 'sc-3', skillName: '普通 Skill', isOfficial: null, isRecommended: false }] },
  });

  const { items } = await botEditorService.searchSkillCenterSkills('', 1);
  expect(items).toEqual([
    expect.objectContaining({
      id: 'sc-3',
      isOfficial: undefined,
      isRecommended: undefined,
      tags: undefined,
    }),
  ]);
});

it('打开添加 MCP 时只按需加载市场 MCP，不加载 Skill 候选接口', async () => {
  controller.searchMarketMcpServers.mockResolvedValue({
    data: {
      total: 21,
      items: [
        { server_code: 'mcp.weather', name: '天气 MCP', icon: 'https://example/weather.png', tags: ['天气'] },
      ],
    },
  });

  const result = await botEditorService.loadCapabilityCandidates(
    'bot-1',
    '12',
    'mcp',
    {
      source: 'open-platform',
      keyword: '天气',
    },
    'owner-1',
  );

  expect(result.availableMcps).toEqual([
    expect.objectContaining({
      serverCode: 'mcp.weather',
      icon: 'https://example/weather.png',
      tags: ['天气'],
    }),
  ]);
  // 滚动加载：total=21 > 1*20 → hasMore；市场搜索带分页参数。
  expect(result.hasMore).toBe(true);
  expect(controller.listBotMcps).toHaveBeenCalledWith('bot-1', 'owner-1');
  expect(controller.searchMarketMcpServers).toHaveBeenCalledWith({
    keyword: '天气',
    tenants: ['THIRD_PARTNER'],
    page: 1,
    pageSize: 20,
  });
  expect(controller.listRepositorySkills).not.toHaveBeenCalled();
  expect(controller.listConsumableSpaceSkills).not.toHaveBeenCalled();
});

it('MCP 市场续读携带 page，末页 hasMore=false', async () => {
  controller.searchMarketMcpServers.mockResolvedValue({
    data: { total: 25, items: [{ server_code: 'mcp.tail', name: '末页 MCP' }] },
  });

  const result = await botEditorService.loadCapabilityCandidates('bot-1', '12', 'mcp', {
    source: 'internal',
    keyword: '',
    page: 2,
  });

  expect(result.availableMcps).toEqual([expect.objectContaining({ serverCode: 'mcp.tail' })]);
  expect(result.hasMore).toBe(false);
  expect(controller.searchMarketMcpServers).toHaveBeenCalledWith({
    keyword: undefined,
    tenants: undefined,
    page: 2,
    pageSize: 20,
  });
});

it('通过 Bot OpenAPI 加载并注册副屏 CDN', async () => {
  controller.listRenderScreens.mockResolvedValue({
    data: {
      total: 1,
      items: [{ id: 1, name: 'demo-library', cdn_url: 'https://cdn.example.com/demo.js', creator_id: '149608' }],
    },
  });

  await expect(botEditorService.registerRenderScreenLibraries('bot-1', 'owner-1')).resolves.toBe(1);

  expect(controller.listRenderScreens).toHaveBeenCalledWith('bot-1', 'owner-1');
  expect(getLibraryCdn('demo-library')).toBe('https://cdn.example.com/demo.js');
});

it('首屏只加载资源根目录，不递归遍历子目录', async () => {
  controller.listResources.mockResolvedValue({
    data: {
      total: 2,
      items: [
        { path: 'config', name: 'config', type: 'folder' },
        { path: '.claude/skills-local', name: 'skills-local', type: 'folder' },
      ],
    },
  });

  const result = await botEditorService.load('bot-1');

  expect(result.resources).toEqual([
    expect.objectContaining({ path: 'config', parentPath: '' }),
    expect.objectContaining({ path: '.claude/skills-local', parentPath: '' }),
  ]);
  expect(controller.listResources).toHaveBeenCalledTimes(1);
  // 第 4/5 参为缺省 suppress 与寻址（ResourceRuntimeScope，openspec add-chat-drawer-bot-resource-tab 后透传位）
  expect(controller.listResources).toHaveBeenCalledWith('bot-1', '', undefined, false, undefined);
});

it('按请求目录记录资源父级，不根据资源 path 字符串猜测层级', async () => {
  controller.listResources.mockResolvedValue({
    data: { total: 1, items: [{ path: 'config/deep/file.txt', name: 'file.txt', type: 'file' }] },
  });

  await expect(botEditorService.listResources('bot-1', 'config')).resolves.toEqual([
    expect.objectContaining({ path: 'config/deep/file.txt', parentPath: 'config' }),
  ]);
});

it('上传本地 Skill 目录后只返回我的 Skill，不立即绑定能力集', async () => {
  controller.uploadSkillFolder.mockResolvedValue({
    data: { operation: 'created', skill: { skill_id: 'skill-local', name: '本地 Skill', active: true } },
  });

  await expect(botEditorService.uploadSkillFolder('bot-1', [], 'owner-1')).resolves.toEqual(
    expect.objectContaining({ id: 'skill-local', source: 'local' }),
  );
  expect(controller.uploadSkillFolder).toHaveBeenCalledWith('bot-1', [], 'owner-1');
  expect(controller.setSkillSetMcp).not.toHaveBeenCalled();
});

it('添加 MCP 前校验权限，无权限时阻止绑定', async () => {
  controller.getMcpPermission.mockResolvedValue({ data: { has_access: false, tool_permissions: {} } });

  await expect(botEditorService.setSkillSetMcp('bot-1', 'set-1', 'mcp.private', true)).rejects.toThrow(
    '无法添加，请去 MCP 详情页申请权限后重试',
  );
  expect(controller.setSkillSetMcp).not.toHaveBeenCalled();
});

it('协作者添加 MCP 时由后端校验 Bot 所有者，不用协作者的个人权限拦截', async () => {
  controller.setSkillSetMcp.mockResolvedValueOnce({ data: { changed: true } });
  await botEditorService.setSkillSetMcp('bot-1', 'set-1', 'mcp.private', true, 'owner-1', false);
  expect(controller.getMcpPermission).not.toHaveBeenCalled();
  expect(controller.setSkillSetMcp).toHaveBeenCalledWith('bot-1', 'set-1', 'mcp.private', true, 'owner-1');
});

it('MCP 权限通过后再绑定能力集', async () => {
  controller.getMcpPermission.mockResolvedValue({ data: { has_access: true, tool_permissions: {} } });
  controller.setSkillSetMcp.mockResolvedValue({ data: { changed: true } });

  await botEditorService.setSkillSetMcp('bot-1', 'set-1', 'mcp.public', true);

  expect(controller.getMcpPermission).toHaveBeenCalledWith('mcp.public');
  expect(controller.setSkillSetMcp).toHaveBeenCalledWith('bot-1', 'set-1', 'mcp.public', true, undefined);
});

it('读取并持久化 MCP caller 模式，不在前端模拟', async () => {
  controller.getCallerContext.mockResolvedValue({
    data: { editable: true, mcp_call_types: { 'mcp.weather': 'caller' }, cli_call_types: {} },
  });
  controller.updateMcpCallType.mockResolvedValue({
    data: { server_code: 'mcp.weather', call_type: 'owner', bot_call_type: 'owner' },
  });

  await expect(botEditorService.getCallerContext('bot-1', 'owner-1')).resolves.toEqual({
    editable: true,
    mcpCallTypes: { 'mcp.weather': 'caller' },
    cliCallTypes: {},
  });
  await expect(botEditorService.updateMcpCallType('bot-1', 'mcp.weather', 'owner', 'owner-1')).resolves.toBe('owner');
  expect(controller.getCallerContext).toHaveBeenCalledWith('bot-1', 'owner-1');
  expect(controller.updateMcpCallType).toHaveBeenCalledWith('bot-1', 'mcp.weather', 'owner', 'owner-1');
});

it('getCallerContext 透传 bot_call_type 为 botCallType', async () => {
  controller.getCallerContext.mockResolvedValue({
    data: { editable: false, bot_call_type: 'caller', mcp_call_types: {}, cli_call_types: {} },
  });
  await expect(botEditorService.getCallerContext('bot-2')).resolves.toEqual({
    editable: false,
    botCallType: 'caller',
    mcpCallTypes: {},
    cliCallTypes: {},
  });
});

it('我的 Skill 仅请求当前 Bot 的 LOCAL 分页，保留激活和未激活项并透传 owner', async () => {
  const items = Array.from({ length: 20 }, (_, i) => ({ skill_id: `local-${i}`, name: `Local ${i}`, active: i === 0 }));
  controller.listSkills.mockImplementation(async (_botId, options) => {
    if (options?.source !== 'LOCAL') {
      return { data: { total: 1, items: [{ skill_id: 'other-bot-shared', name: 'Other Bot', active: true }] } };
    }
    return {
      data: {
        total: 21,
        items: options.page === 1 ? items : [{ skill_id: 'last-local', name: 'Last', active: false }],
      },
    };
  });
  const result = await botEditorService.load('bot-1', 'owner-1');
  expect(result.skills).toHaveLength(21);
  expect(result.skills.map((skill) => skill.id)).not.toContain('other-bot-shared');
  expect(result.skills[0].active).toBe(true);
  expect(result.skills[20].active).toBe(false);
  expect(controller.listSkills).toHaveBeenNthCalledWith(1, 'bot-1', {
    source: 'LOCAL',
    owner_id: 'owner-1',
    page: 1,
    page_size: 20,
  });
  expect(controller.listSkills).toHaveBeenNthCalledWith(2, 'bot-1', {
    source: 'LOCAL',
    owner_id: 'owner-1',
    page: 2,
    page_size: 20,
  });
});

it('协作者加载编辑配置时为非敏感 Bot 子资源透传 owner', async () => {
  controller.listSkillSetSkills.mockResolvedValue({ data: [] });
  await botEditorService.load('bot-1', 'owner-1');

  expect(controller.listSkillSetResources).toHaveBeenCalledWith('bot-1', 'owner-1');
  expect(controller.listSkillSetSkills).toHaveBeenCalledWith('bot-1', '600005', 'owner-1');
  // 第 4/5 参为缺省 suppress 与寻址（resource runtime scope 透传位）
  expect(controller.listResources).toHaveBeenCalledWith('bot-1', '', 'owner-1', false, undefined);
  expect(controller.listRenderScreens).toHaveBeenCalledWith('bot-1', 'owner-1');
  expect(controller.listRoutines).not.toHaveBeenCalled();
  expect(controller.getEngineConfig).not.toHaveBeenCalled();
  expect(controller.getEngineStatus).toHaveBeenCalledWith('bot-1', 'owner-1');
  expect(controller.getApprovalConfig).not.toHaveBeenCalled();
});

it('发布审批由通用配置按需加载并透传 owner', async () => {
  controller.getApprovalConfig.mockResolvedValue({ data: { should_approval: true } });

  await expect(botEditorService.loadApproval('bot-1', 'owner-1')).resolves.toBe(true);

  expect(controller.getApprovalConfig).toHaveBeenCalledWith('bot-1', 'owner-1');
});

it('引擎配置仅通过独立方法按需加载并透传 owner', async () => {
  controller.getEngineConfig.mockResolvedValue({ data: { token: 'sensitive' } });

  await expect(botEditorService.loadEngineConfig('bot-1', 'owner-1')).resolves.toEqual({ token: 'sensitive' });

  expect(controller.getEngineConfig).toHaveBeenCalledWith('bot-1', 'owner-1');
});

it('引擎默认配置按需读取并只返回 config 对象', async () => {
  controller.getEngineDefaultConfig.mockResolvedValue({ data: { config: { model: 'default-model' } } });

  await expect(botEditorService.loadDefaultEngineConfig('bot-1', 'owner-1')).resolves.toEqual({
    model: 'default-model',
  });
  expect(controller.getEngineDefaultConfig).toHaveBeenCalledWith('bot-1', 'owner-1');
});

it('编辑配置不再加载已迁移到独立管理页的定时任务', async () => {
  const result = await botEditorService.load('bot-1');
  expect(controller.listRoutines).not.toHaveBeenCalled();
  expect(result.routines).toEqual([]);
});

it('定时任务模型通过 Bot 模型 OpenAPI 按需加载', async () => {
  controller.listModels.mockResolvedValue({
    data: { total: 1, items: [{ model_id: 'qwen-max', name: 'Qwen Max', provider: 'qwen' }] },
  });

  await expect(botEditorService.listRoutineModels('bot-1', 'owner-1')).resolves.toEqual([
    { id: 'qwen-max', name: 'Qwen Max', provider: 'qwen' },
  ]);
  expect(controller.listModels).toHaveBeenCalledWith('bot-1', 'owner-1');
});

it('超过 20 项时明确拒绝，不静默截断提交', async () => {
  await expect(
    botEditorService.addSkillCenterReferences(
      'bot-1',
      'set-1',
      Array.from({ length: 21 }, (_, i) => `sc-${i}`),
    ),
  ).rejects.toThrow('一次最多添加 20 个 Skill');
  expect(controller.createSkillCenterReferences).not.toHaveBeenCalled();
});

it('新建能力集明确返回未启用时兼容自动启用', async () => {
  controller.createSkillSet.mockResolvedValue({
    data: { id: 'set-1', name: '研发能力集', is_default: false, is_active: false },
  });
  controller.setSkillSetActive.mockResolvedValue({
    data: { id: 'set-1', name: '研发能力集', is_default: false, is_active: true },
  });

  await botEditorService.createSkillSet('bot-1', '研发能力集', 'owner-1');

  expect(controller.createSkillSet).toHaveBeenCalledWith('bot-1', { name: '研发能力集' }, 'owner-1');
  expect(controller.setSkillSetActive).toHaveBeenCalledWith('bot-1', 'set-1', true, 'owner-1');
});

it('新建能力集已启用时不重复触发运行时激活', async () => {
  const created = { data: { id: 'set-1', name: '研发能力集', is_default: false, is_active: true } };
  controller.createSkillSet.mockResolvedValueOnce(created);
  await expect(botEditorService.createSkillSet('bot-1', '研发能力集', 'owner-1')).resolves.toBe(created);
  expect(controller.setSkillSetActive).not.toHaveBeenCalled();
});

it('新建响应缺少状态时保留历史激活兼容逻辑', async () => {
  // 模拟旧服务端缺少当前 DTO 必填字段的实际 JSON 响应。
  controller.createSkillSet.mockResolvedValueOnce(JSON.parse('{"data":{"id":"set-1","name":"研发能力集"}}'));
  await botEditorService.createSkillSet('bot-1', '研发能力集', 'owner-1');
  expect(controller.setSkillSetActive).toHaveBeenCalledWith('bot-1', 'set-1', true, 'owner-1');
});

it('启停能力集按服务端 is_active 返回最终状态，业务失败不得视为成功', async () => {
  const set = { id: 'set-1', name: '个人能力集', isDefault: false, active: true, skills: [], mcps: [], clis: [] };
  controller.setSkillSetActive.mockResolvedValueOnce({
    code: 200000,
    data: { id: 'set-1', name: '个人能力集', is_default: false, is_active: false },
  });
  await expect(botEditorService.setSkillSetActive('bot-1', set, false)).resolves.toEqual({
    id: 'set-1',
    active: false,
  });
  controller.setSkillSetActive.mockResolvedValueOnce({ code: 500000, message: '同步失败', data: undefined });
  await expect(botEditorService.setSkillSetActive('bot-1', set, true)).rejects.toThrow('同步失败');
  controller.setSkillSetActive.mockResolvedValueOnce({
    code: 200000,
    data: { id: 'other-set', name: '其他能力集', is_default: false, is_active: true },
  });
  await expect(botEditorService.setSkillSetActive('bot-1', set, true)).rejects.toThrow('能力集状态未确认');
});

it('相同定时任务的并发创建复用同一个请求', async () => {
  let resolveCreate: ((value: { data: undefined }) => void) | undefined;
  controller.createRoutine.mockImplementation(
    () =>
      new Promise((resolve) => {
        resolveCreate = resolve;
      }),
  );
  const input = {
    name: '日报',
    cron: '0 9 * * *',
    command: '生成日报',
    enabled: true,
    model: 'qwen-max',
    timeoutSecs: 1800,
  };

  const first = botEditorService.createRoutine('bot-1', input, 'owner-1');
  const second = botEditorService.createRoutine('bot-1', input, 'owner-1');

  expect(controller.createRoutine).toHaveBeenCalledTimes(1);
  expect(controller.createRoutine).toHaveBeenCalledWith(
    'bot-1',
    expect.objectContaining({ model: 'qwen-max', timeout_secs: 1800 }),
    'owner-1',
  );
  resolveCreate?.({ data: undefined });
  await expect(Promise.all([first, second])).resolves.toHaveLength(2);
});

it('loads actual Local Skill and MCP facts without inventing set membership or authorization', async () => {
  controller.listSkillSetResources.mockResolvedValue({ data: [] });
  controller.listSkills.mockResolvedValue({ data: { total: 1, items: [
    { skill_id: 'local-review', name: 'writing-review', source: 'LOCAL', active: true },
  ] } });
  controller.listBotMcps.mockResolvedValue({ data: [{ server_code: 'project-tools', active: true }] });
  const result = await botEditorService.load('bot-with-capabilities');
  expect(result.skills).toEqual([expect.objectContaining({ id: 'local-review', source: 'local', active: true })]);
  expect(result.mcps).toEqual([{ serverCode: 'project-tools', name: 'project-tools', active: true }]);
  expect(result.skillSets).toEqual([]);
});

it('keeps the original capability read error without fabricating enabled or authorized facts', async () => {
  controller.listSkillSetResources.mockResolvedValue({ data: [] });
  controller.listBotMcps.mockRejectedValue(new Error('MCP access denied'));
  const result = await botEditorService.load('bot-with-capabilities');
  expect(result.mcps).toEqual([]);
  expect(result.capabilityLoadError).toBe('MCP：MCP access denied');
  expect(result.errors).toBe(1);
});

it('loads shared Bot MCP facts using the same addressed owner as other configuration reads', async () => {
  controller.listSkillSetResources.mockResolvedValue({ data: [] });
  controller.listBotMcps.mockImplementation(async (_botId, ownerId) => {
    if (ownerId !== 'owner-77') throw new Error('404 Not found');
    return { data: [{ server_code: 'shared-project-tools', active: true }] };
  });
  const result = await botEditorService.load('shared-bot', 'owner-77');
  expect(result.mcps).toEqual([{ serverCode: 'shared-project-tools', name: 'shared-project-tools', active: true }]);
  expect(result.capabilityLoadError).toBeUndefined();
  expect(result.errors).toBe(0);
});

it('getCallerContext 透传 options.suppressErrorNotification(2026-11-19 二轮勘误:探测失败零提示)', async () => {
  controller.getCallerContext.mockResolvedValue({
    data: { editable: false, bot_call_type: 'owner', mcp_call_types: {}, cli_call_types: {} },
  });
  await botEditorService.getCallerContext('bot-3', 'owner-3', { suppressErrorNotification: true });
  expect(controller.getCallerContext).toHaveBeenCalledWith('bot-3', 'owner-3', { suppressErrorNotification: true });
  // 缺省形态不带第三参,编辑器既有调用零扰动。
  await botEditorService.getCallerContext('bot-3', 'owner-3');
  expect(controller.getCallerContext).toHaveBeenLastCalledWith('bot-3', 'owner-3');
});

it('资源四接口透传会话运行环境寻址（stage/device_uuid，openspec add-chat-drawer-bot-resource-tab）', async () => {
  const scope = { stage: 'online' as const, deviceUuid: 'dev-9' };
  controller.previewResource.mockResolvedValue({
    data: { path: 'docs/a.md', content_type: 'text/plain', content: 'x' },
  });
  controller.downloadResource.mockResolvedValue(new Blob());
  controller.downloadResourceDirectory.mockResolvedValue(new Blob());

  // 静默分支（chat 404 探测依赖 suppress+scope 组合）：controller 第 4 参为 suppress、第 5 参为 scope
  await botEditorService.listResources('bot-1', 'docs', 'owner-1', true, scope);
  expect(controller.listResources).toHaveBeenLastCalledWith('bot-1', 'docs', 'owner-1', true, scope);

  // 常规分支：suppress 显式 false，scope 紧随其后
  await botEditorService.listResources('bot-1', 'docs', 'owner-1', false, scope);
  expect(controller.listResources).toHaveBeenLastCalledWith('bot-1', 'docs', 'owner-1', false, scope);

  // 文本路径走 preview 通道（图片路径才走 download 兜底，与 workshop 语义一致）
  await botEditorService.previewResource('bot-1', 'docs/a.md', 'owner-1', scope);
  expect(controller.previewResource).toHaveBeenLastCalledWith('bot-1', 'docs/a.md', 'owner-1', scope);

  await botEditorService.downloadResource('bot-1', 'docs/a.md', 'owner-1', scope);
  expect(controller.downloadResource).toHaveBeenLastCalledWith('bot-1', 'docs/a.md', 'owner-1', scope);

  await botEditorService.downloadResourceDirectory('bot-1', 'docs', 'owner-1', scope);
  expect(controller.downloadResourceDirectory).toHaveBeenLastCalledWith('bot-1', 'docs', 'owner-1', scope);
});

it('资源四接口缺省不传寻址（workshop 编辑面现状形态保持）', async () => {
  await botEditorService.listResources('bot-1', 'docs');
  expect(controller.listResources).toHaveBeenLastCalledWith('bot-1', 'docs', undefined, false, undefined);
});
