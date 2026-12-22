import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { afterEach, describe, expect, jest, test } from '@jest/globals';

const ok = () =>
  Promise.resolve({
    ok: true,
    headers: new Headers({ 'content-type': 'application/json' }),
    json: async () => ({ code: 200000, data: null }),
    blob: async () => new Blob(),
  } as Response);
describe('botEditorController', () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });
  test.each([
    [
      'skills',
      () => botEditorController.listSkills('bot-1'),
      '/openapi/v1/bots/bot-1/skills?page=1&page_size=100',
      'GET',
    ],
    [
      'skill delete',
      () => botEditorController.deleteSkill('bot-1', 'skill-9'),
      '/openapi/v1/bots/bot-1/skills/skill-9',
      'DELETE',
    ],
    [
      'resources',
      () => botEditorController.listResources('bot-1', 'docs'),
      '/openapi/v1/bots/bot-1/resources?path=docs&page=1&page_size=100',
      'GET',
    ],
    [
      'resource directory download',
      () => botEditorController.downloadResourceDirectory('bot-1', 'docs/spec'),
      '/openapi/v1/bots/bot-1/resources/download-dir?path=docs%2Fspec',
      'GET',
    ],
    [
      'routines',
      () => botEditorController.listRoutines('bot-1'),
      '/openapi/v1/bots/bot-1/routines?page=1&page_size=100',
      'GET',
    ],
    [
      'routine models',
      () => botEditorController.listModels('bot-1'),
      '/openapi/v1/bots/bot-1/models?page=1&page_size=100',
      'GET',
    ],
    [
      'routine runs',
      () => botEditorController.listRoutineRuns('bot-1', 'routine-1'),
      '/openapi/v1/bots/bot-1/routines/routine-1/runs?page=1&page_size=20',
      'GET',
    ],
    [
      'identity files',
      () => botEditorController.listIdentityFiles('bot-1', 'owner-1'),
      '/openapi/v1/bots/bot-1/identity?owner_id=owner-1',
      'GET',
    ],
    [
      'channels',
      () => botEditorController.listChannels('bot-1', 'owner-1'),
      '/openapi/v1/bots/bot-1/channels?page=1&page_size=100&stage=draft&owner_id=owner-1',
      'GET',
    ],
    [
      'draft caller context',
      () => botEditorController.getCallerContext('bot-1'),
      '/openapi/v1/bots/bot-1/caller-context?stage=draft',
      'GET',
    ],
    [
      'engine config',
      () => botEditorController.getEngineConfig('bot-1'),
      '/openapi/v1/bots/bot-1/engine/config',
      'GET',
    ],
    [
      'engine default config',
      () => botEditorController.getEngineDefaultConfig('bot-1'),
      '/openapi/v1/bots/bot-1/engine/default-config',
      'GET',
    ],
    [
      'engine status',
      () => botEditorController.getEngineStatus('bot-1'),
      '/openapi/v1/bots/bot-1/engine/status',
      'GET',
    ],
    [
      'approval',
      () => botEditorController.getApprovalConfig('bot-1'),
      '/openapi/v1/bots/bot-1/lifecycle/approval',
      'GET',
    ],
    ['bot MCPs', () => botEditorController.listBotMcps('bot-1'), '/openapi/v1/bots/bot-1/mcps', 'GET'],
    ['MCP market', () => botEditorController.searchMarketMcpServers(), '/openapi/v1/bots/market/mcp-servers', 'POST'],
    [
      'MCP permission',
      () => botEditorController.getMcpPermission('mcp.weather'),
      '/openapi/v1/bots/mcp/servers/mcp.weather/permissions',
      'GET',
    ],
    [
      'Skill market',
      () => botEditorController.listRepositorySkills(),
      '/openapi/v1/bots/skills/repository?page=1&page_size=100&sort=latest',
      'GET',
    ],
    [
      'Skill workshop',
      () => botEditorController.listConsumableSpaceSkills('12'),
      '/openapi/v1/bots/spaces/12/skills/consumable?page=1&page_size=100',
      'GET',
    ],
    [
      'render screens',
      () => botEditorController.listRenderScreens('bot-1'),
      '/openapi/v1/bots/bot-1/render-screens',
      'GET',
    ],
    ['service lifecycle', () => botEditorController.getLifecycle('bot-1'), '/openapi/v1/bots/bot-1/lifecycle', 'GET'],
    [
      'service edit lock',
      () => botEditorController.getEditLock('bot-1', 'owner-1'),
      '/openapi/v1/bots/bot-1/edit-lock?owner_id=owner-1',
      'GET',
    ],
    ['skill sets', () => botEditorController.listSkillSets('bot-1'), '/openapi/v1/bots/bot-1/skill-sets', 'GET'],
    [
      'skill set resources',
      () => botEditorController.listSkillSetResources('bot-1'),
      '/openapi/v1/bots/bot-1/skill-sets/resources',
      'GET',
    ],
    [
      'skill set members',
      () => botEditorController.listSkillSetSkills('bot-1', '7'),
      '/openapi/v1/bots/bot-1/skill-sets/7/skills',
      'GET',
    ],
  ])('%s uses the bot-addressed OpenAPI', async (_label, invoke, url, method) => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await invoke();
    expect(fetch).toHaveBeenCalledWith(url, expect.objectContaining({ method }));
  });

  it('render screen list passes owner_id for friend bots', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.listRenderScreens('bot-1', 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/render-screens?owner_id=owner-1',
      expect.objectContaining({ method: 'GET' }),
    );
  });
  // 契约锁（2026-12-17 滚动加载 422 实证）：McpMarketSearchRequest 为 _STRICT 模型，
  // 请求体混入多余 key（如外层 page/pageSize）会整单 422「Invalid request」；
  // 外层分页口径必须归一为 page_num/page_size 后再进 body。
  it('MCP 市场搜索请求体只携带后端契约字段且分页归一为 page_num/page_size', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.searchMarketMcpServers({
      keyword: '天气',
      tenants: ['THIRD_PARTNER'],
      page: 2,
      pageSize: 20,
    });
    const body = JSON.parse(String(fetch.mock.calls[0]?.[1]?.body)) as Record<string, unknown>;
    expect(body).toEqual({ keyword: '天气', tenants: ['THIRD_PARTNER'], page_num: 2, page_size: 20 });
  });
  test.each([
    ['skill set resources', () => botEditorController.listSkillSetResources('bot-1', 'owner-1')],
    ['skill set members', () => botEditorController.listSkillSetSkills('bot-1', '7', 'owner-1')],
    ['resources', () => botEditorController.listResources('bot-1', '', 'owner-1')],
    ['routines', () => botEditorController.listRoutines('bot-1', 'owner-1')],
    ['routine models', () => botEditorController.listModels('bot-1', 'owner-1')],
    ['approval', () => botEditorController.getApprovalConfig('bot-1', 'owner-1')],
    ['engine config', () => botEditorController.getEngineConfig('bot-1', 'owner-1')],
    ['engine default config', () => botEditorController.getEngineDefaultConfig('bot-1', 'owner-1')],
    ['engine status', () => botEditorController.getEngineStatus('bot-1', 'owner-1')],
    ['caller context', () => botEditorController.getCallerContext('bot-1', 'owner-1')],
  ])('%s passes the addressed Bot owner separately from the current user', async (_label, invoke) => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await invoke();
    const url = new URL(String(fetch.mock.calls[0][0]), 'http://localhost');
    expect(url.searchParams.get('owner_id')).toBe('owner-1');
  });
  test('upgrades a running service publication through OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.upgradeLifecycle('bot-1', 17);
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/lifecycle/17/upgrade',
      expect.objectContaining({ method: 'POST' }),
    );
  });

  test('releases a service Bot edit lock through OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.releaseEditLock('bot-1', 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/edit-lock?owner_id=owner-1',
      expect.objectContaining({ method: 'DELETE' }),
    );
  });
  test('steals a service Bot edit lock through OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.stealEditLock('bot-1', 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/edit-lock/steal?owner_id=owner-1',
      expect.objectContaining({ method: 'POST' }),
    );
  });
  test('updates approval through the lifecycle OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.updateApprovalConfig('bot-1', true, 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/lifecycle/approval?owner_id=owner-1',
      expect.objectContaining({ method: 'PUT', body: JSON.stringify({ should_approval: true }) }),
    );
  });
  test('updates the MCP caller mode through OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.updateMcpCallType('bot-1', 'mcp/weather', 'caller', 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/mcps/mcp%2Fweather/call-type?owner_id=owner-1',
      expect.objectContaining({ method: 'PATCH', body: JSON.stringify({ call_type: 'caller' }) }),
    );
  });
  test('advances a service publication through the lifecycle OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.advanceLifecycle('bot-1', 'prestable');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/lifecycle/advance',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ stage: 'prestable' }) }),
    );
  });
  test('forwards manual publish mode on the online lifecycle advance', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.advanceLifecycle('bot-1', 'online', 'owner-1', 'manual');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/lifecycle/advance?owner_id=owner-1',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ stage: 'online', publish_mode: 'manual' }),
      }),
    );
  });
  test('approves a manual-mode batch through the lifecycle OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.approvePublication('bot-1', 7, 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/lifecycle/7/approve?owner_id=owner-1',
      expect.objectContaining({ method: 'POST' }),
    );
  });
  test('resets a failed publication to draft with the contracted entity_id query', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.resetToDraftLifecycle('bot-1', 3, 'entity-9');
    // 契约（frontend-interaction.md §3）：query 显式 entity_id（不传退役别名 owner_id），body 仅 version。
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/lifecycle/reset-to-draft?entity_id=entity-9',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ version: 3 }) }),
    );
  });
  test('uploads Skill ZIP as a raw body', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    const body = new Uint8Array([1, 2, 3]).buffer;
    await botEditorController.uploadSkill('bot-1', body);
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/skills',
      expect.objectContaining({
        method: 'POST',
        body,
        headers: expect.objectContaining({ 'Content-Type': 'application/zip' }),
      }),
    );
  });
  test('uploads a Skill directory as multipart files with relative paths', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    const file = new File(['content'], 'SKILL.md', { type: 'text/markdown' });
    Object.defineProperty(file, 'webkitRelativePath', { value: 'demo/SKILL.md' });
    await botEditorController.uploadSkillFolder('bot-1', [file]);
    const [, init] = fetch.mock.calls[0];
    expect(fetch.mock.calls[0][0]).toBe('/openapi/v1/bots/bot-1/skills/upload-folder');
    expect(init).toEqual(expect.objectContaining({ method: 'POST', body: expect.any(FormData) }));
    expect((init?.body as FormData).get('file_paths')).toBe('["demo/SKILL.md"]');
  });
  test('writes render screen through Bot-addressed OpenAPI', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.createRenderScreen(
      'bot-1',
      { name: 'overview', cdn_url: 'https://cdn.example/screen.js' },
      'owner-1',
    );
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/render-screens?owner_id=owner-1',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ name: 'overview', cdn_url: 'https://cdn.example/screen.js' }),
      }),
    );
  });
  test('creates a SkillSet with the required idempotency header', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.createSkillSet('bot-1', { name: '研发能力' }, 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/skill-sets?owner_id=owner-1',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ name: '研发能力' }),
        headers: expect.objectContaining({ 'Idempotency-Key': expect.any(String) }),
      }),
    );
  });
  test('uses the addressed owner when activating a skill set', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.setSkillSetActive('bot-1', '7', true, 'owner-1');
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/skill-sets/7/activate?owner_id=owner-1',
      expect.objectContaining({ method: 'POST' }),
    );
  });
  test('adds an MCP to a SkillSet with PUT', async () => {
    const fetch = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.setSkillSetMcp('bot-1', '7', 'mcp.weather', true);
    expect(fetch).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/skill-sets/7/mcps/mcp.weather',
      expect.objectContaining({ method: 'PUT' }),
    );
  });
});

test('LOCAL Skill 请求携带当前用户、Bot owner 与分页参数', async () => {
  const fetchSpy = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
  try {
    await botEditorController.listSkills('bot-1', {
      source: 'LOCAL',
      owner_id: 'owner-1',
      user_id: '900005',
      page: 2,
      page_size: 20,
    });
    const url = new URL(String(fetchSpy.mock.calls[0][0]), 'http://localhost');
    expect(url.pathname).toBe('/openapi/v1/bots/bot-1/skills');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      source: 'LOCAL',
      owner_id: 'owner-1',
      user_id: '900005',
      page: '2',
      page_size: '20',
    });
  } finally {
    fetchSpy.mockRestore();
  }
});

test('MCP read addresses the Bot owner separately from the acting user', async () => {
  const configuredUser = Object.getOwnPropertyDescriptor(globalThis, 'TEAMCLAW_OPENAPI_USER_ID');
  Object.defineProperty(globalThis, 'TEAMCLAW_OPENAPI_USER_ID', { configurable: true, value: '001' });
  const fetchSpy = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
  try {
    await botEditorController.listBotMcps('shared-bot', 'owner-77');
    const url = new URL(String(fetchSpy.mock.calls[0][0]), 'http://localhost');
    expect(url.pathname).toBe('/openapi/v1/bots/shared-bot/mcps');
    expect(url.searchParams.get('user_id')).toBe('001');
    expect(url.searchParams.get('owner_id')).toBe('owner-77');
  } finally {
    fetchSpy.mockRestore();
    if (configuredUser) Object.defineProperty(globalThis, 'TEAMCLAW_OPENAPI_USER_ID', configuredUser);
    else Reflect.deleteProperty(globalThis, 'TEAMCLAW_OPENAPI_USER_ID');
  }
});

test.each([
  ['activate Skill', () => botEditorController.setSkillActive('shared-bot', 'skill-1', true, 'owner-77')],
  ['delete Skill', () => botEditorController.deleteSkill('shared-bot', 'skill-1', 'owner-77')],
  ['upload Skill', () => botEditorController.uploadSkill('shared-bot', new ArrayBuffer(0), 'owner-77')],
  ['upload Skill folder', () => botEditorController.uploadSkillFolder('shared-bot', [], 'owner-77')],
  ['activate MCP', () => botEditorController.setMcpActive('shared-bot', 'mcp.weather', true, 'owner-77')],
  ['create channel', () => botEditorController.createChannel('shared-bot', {}, 'owner-77')],
  ['update channel', () => botEditorController.updateChannel('shared-bot', 1, {}, 'owner-77')],
  ['update channel status', () => botEditorController.setChannelStatus('shared-bot', 1, 'active', 'owner-77')],
  ['delete channel', () => botEditorController.deleteChannel('shared-bot', 1, 'owner-77')],
])('%s addresses the Bot owner for collaborator mutations', async (_label, invoke) => {
  const fetchSpy = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
  await invoke();
  const url = new URL(String(fetchSpy.mock.calls[0][0]), 'http://localhost');
  expect(url.searchParams.get('owner_id')).toBe('owner-77');
});

// 会话侧只读资源目录（openspec add-chat-drawer-bot-resource-tab）：
// chat 视角按会话运行环境寻址（stage=会话运行阶段、device_uuid=选中实例）；
// workshop 编辑面不传时不新增 query 键，现状形态逐字节保持。
// 注：文件尾部的顶层测试区（上方 describe 已闭合）不受其 afterEach 恢复圈约束，
// mutations 块的 spy 调用会跨用例残留 —— 本 describe 自带恢复，先清桩再断言 calls[0]。
describe('资源接口运行环境寻址（add-chat-drawer-bot-resource-tab）', () => {
  const readScope = { stage: 'online' as const, deviceUuid: 'dev-9' };

  beforeEach(() => {
    jest.restoreAllMocks();
  });

  test('listResources 携带会话运行环境寻址', async () => {
    const fetchSpy = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await botEditorController.listResources('bot-1', 'docs', 'owner-1', false, readScope);
    expect(fetchSpy).toHaveBeenCalledWith(
      '/openapi/v1/bots/bot-1/resources?path=docs&page=1&page_size=100&owner_id=owner-1&stage=online&device_uuid=dev-9',
      expect.objectContaining({ method: 'GET' }),
    );
  });

  test.each([
    ['preview', () => botEditorController.previewResource('bot-1', 'docs/a.md', 'owner-1', readScope)],
    ['file download', () => botEditorController.downloadResource('bot-1', 'docs/a.md', 'owner-1', readScope)],
    ['directory download', () => botEditorController.downloadResourceDirectory('bot-1', 'docs', 'owner-1', readScope)],
  ])('%s 携带 stage 与 device_uuid（与 owner_id 并存）', async (_label, invoke) => {
    const fetchSpy = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await invoke();
    const url = new URL(String(fetchSpy.mock.calls[0][0]), 'http://localhost');
    expect(url.searchParams.get('stage')).toBe('online');
    expect(url.searchParams.get('device_uuid')).toBe('dev-9');
    expect(url.searchParams.get('owner_id')).toBe('owner-1');
  });

  test.each([
    ['list', () => botEditorController.listResources('bot-1', 'docs')],
    ['preview', () => botEditorController.previewResource('bot-1', 'docs/a.md')],
    ['file download', () => botEditorController.downloadResource('bot-1', 'docs/a.md')],
    ['directory download', () => botEditorController.downloadResourceDirectory('bot-1', 'docs')],
  ])('%s 未传寻址时不新增 query 键（workshop 编辑面现状保持）', async (_label, invoke) => {
    const fetchSpy = jest.spyOn(globalThis, 'fetch').mockImplementation(ok);
    await invoke();
    const url = new URL(String(fetchSpy.mock.calls[0][0]), 'http://localhost');
    expect(url.searchParams.has('stage')).toBe(false);
    expect(url.searchParams.has('device_uuid')).toBe(false);
  });
});
