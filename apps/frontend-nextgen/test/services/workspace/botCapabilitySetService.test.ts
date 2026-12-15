/** /skill、/mcp 同源数据源回归（2.0 重构）：skill-sets/resources 按 is_active 过滤后
 * 扁平淡化；skills 逐集扇出并去重，单集失败降级不阻塞；MCP 按 server_code 去重。 */
import { botEditorController } from '@/services/backendApi/bots/botEditorController';
import { listFlatActiveMcps, listFlatActiveSkills } from '@/services/workspace/botCapabilitySetService';

jest.mock('@/services/backendApi/bots/botEditorController', () => ({
  botEditorController: {
    listSkillSetResources: jest.fn(),
    listSkillSetSkills: jest.fn(),
  },
}));

const mockedResources = botEditorController.listSkillSetResources as jest.Mock;
const mockedSetSkills = botEditorController.listSkillSetSkills as jest.Mock;

const setOf = (id: string, active: boolean, mcps: Array<{ server_code: string; name?: string; description?: string }> = []) => ({
  id,
  name: `能力集-${id}`,
  is_default: false,
  is_active: active,
  mcps,
  clis: [],
});

describe('listFlatActiveSkills', () => {
  beforeEach(() => jest.clearAllMocks());

  it('只展开 is_active 能力集，跨集去重并保持首次出现顺序', async () => {
    mockedResources.mockResolvedValue({
      data: [setOf('1', true), setOf('2', false), setOf('3', true)],
    });
    mockedSetSkills.mockImplementation((_botId: string, setId: string) => Promise.resolve({
      data: setId === '1'
        ? [{ skill_id: 's1', name: 'data-audit', description: '审计' }, { skill_id: 's2', name: 'report' }]
        : [{ skill_id: 's2', name: 'report' }, { skill_id: 's3', name: 'deploy' }],
    }));

    const result = await listFlatActiveSkills('bot-1', 'owner-1');

    expect(mockedResources).toHaveBeenCalledWith('bot-1', 'owner-1');
    expect(mockedSetSkills).toHaveBeenCalledTimes(2);
    expect(mockedSetSkills.mock.calls.map((call) => call[1])).toEqual(['1', '3']);
    expect(result.items).toEqual([
      { skillId: 's1', name: 'data-audit', description: '审计' },
      { skillId: 's2', name: 'report', description: undefined },
      { skillId: 's3', name: 'deploy', description: undefined },
    ]);
    expect(result.failedSetCount).toBe(0);
  });

  it('单集明细失败只计降级数，其它集仍返回', async () => {
    mockedResources.mockResolvedValue({ data: [setOf('1', true), setOf('2', true)] });
    mockedSetSkills
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce({ data: [{ skill_id: 's9', name: 'still-here' }] });

    const result = await listFlatActiveSkills('bot-1');

    expect(result.items).toEqual([{ skillId: 's9', name: 'still-here', description: undefined }]);
    expect(result.failedSetCount).toBe(1);
  });

  it('无已激活能力集时不扇出 skill 请求', async () => {
    mockedResources.mockResolvedValue({ data: [setOf('1', false)] });

    const result = await listFlatActiveSkills('bot-1');

    expect(mockedSetSkills).not.toHaveBeenCalled();
    expect(result).toEqual({ items: [], failedSetCount: 0 });
  });
});

describe('listFlatActiveMcps', () => {
  beforeEach(() => jest.clearAllMocks());

  it('只展开 is_active 能力集的内嵌 mcps，按 server_code 去重', async () => {
    mockedResources.mockResolvedValue({
      data: [
        setOf('1', true, [{ server_code: 'mcp.a', name: 'A', description: '服务A' }]),
        setOf('2', false, [{ server_code: 'mcp.x', name: 'X' }]),
        setOf('3', true, [{ server_code: 'mcp.a', name: 'A 重复' }, { server_code: 'mcp.b', name: 'B' }]),
      ],
    });

    const result = await listFlatActiveMcps('bot-1', 'owner-1');

    expect(result.items).toEqual([
      { serverCode: 'mcp.a', name: 'A', description: '服务A' },
      { serverCode: 'mcp.b', name: 'B', description: undefined },
    ]);
    expect(result.failedSetCount).toBe(0);
  });
});
