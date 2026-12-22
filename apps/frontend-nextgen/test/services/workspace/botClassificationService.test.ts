/** @jest-environment node */
import { queryBotMemberClassifications, queryIsServiceBot } from '@/services/workspace/botClassificationService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { afterEach, expect, it, jest } from '@jest/globals';

function response(body: unknown, status = 200): Response {
  return {
    ok: status < 400,
    status,
    json: async () => body,
    headers: new Headers({ 'content-type': 'application/json' }),
  } as Response;
}
afterEach(() => {
  jest.restoreAllMocks();
  useErrorNotifyStore.getState().reset();
});

it('uses the authenticated minimal classification API and encodes composite identity fields', async () => {
  const fetchMock = jest.spyOn(globalThis, 'fetch').mockResolvedValue(
    response({
      code: 200000,
      data: { bot_id: 'bot/1', bot_type: 'service' },
    }),
  );
  expect(await queryIsServiceBot('bot/1:entity/2')).toBe(true);
  expect(fetchMock).toHaveBeenCalledWith(
    '/openapi/v1/bots/bot%2F1/classification?entity_id=entity%2F2',
    expect.objectContaining({ method: 'GET', credentials: 'include' }),
  );
});

it('skips humans and default bots', async () => {
  const fetchMock = jest.spyOn(globalThis, 'fetch');
  expect(await queryIsServiceBot('human_1')).toBe(false);
  expect(await queryIsServiceBot('default:1')).toBe(false);
  expect(fetchMock).not.toHaveBeenCalled();
});

it.each(['personal', 'desktop'])('does not classify %s as service', async (bot_type) => {
  jest.spyOn(globalThis, 'fetch').mockResolvedValue(response({ code: 200000, data: { bot_type } }));
  expect(await queryIsServiceBot('bot')).toBe(false);
});

it('treats absent unmanaged bots as non-service, but rejects ambiguous and failed queries', async () => {
  jest
    .spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response({ code: 404000, message: 'Not found', data: null }, 404))
    .mockResolvedValueOnce(response({ code: 409000, message: 'ambiguous', data: null }, 409))
    .mockResolvedValueOnce(response({ code: 500000, message: 'failed', data: null }, 500));
  expect(await queryIsServiceBot('absent')).toBe(false);
  expect(useErrorNotifyStore.getState().queue).toEqual([expect.objectContaining({ cancelled: true })]);
  await expect(queryIsServiceBot('ambiguous')).rejects.toThrow('ambiguous');
  await expect(queryIsServiceBot('failed')).rejects.toThrow('failed');
});

it('批量分类一次请求覆盖全部成员并按 actorId 建键', async () => {
  const fetchMock = jest.spyOn(globalThis, 'fetch').mockResolvedValue(
    response({
      code: 200000,
      data: {
        items: [
          { bot_id: 'bot-a', entity_id: '435979', bot_type: 'service', stage: 'verify' },
          { bot_id: 'bot-b', bot_type: 'personal', stage: null },
        ],
      },
    }),
  );

  const result = await queryBotMemberClassifications(['bot-a:435979', 'bot-b', 'human_1', 'default:1']);
  expect(result.get('bot-a:435979')).toEqual({ botType: 'service', stage: 'verify' });
  expect(result.get('bot-b')).toEqual({ botType: 'personal', stage: null });
  // human 前缀过滤，default 本地已知 personal（不发起查询）。
  expect(result.get('default:1')).toEqual({ botType: 'personal', stage: null });
  expect(result.has('human_1')).toBe(false);

  // 单次批量 POST：composite 寻址拆分进 body，裸 botId 不带 entity_id。
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
  expect(url).toBe('/openapi/v1/bots/classifications/queries');
  expect(JSON.parse(String(init.body))).toEqual({
    bots: [
      { bot_id: 'bot-a', entity_id: '435979' },
      { bot_id: 'bot-b' },
    ],
  });
});

it('批量 404（部署窗口）降级为逐个单查且静默', async () => {
  const fetchMock = jest
    .spyOn(globalThis, 'fetch')
    .mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/classifications/queries')) {
        return response({ code: 404000, message: 'route missing', data: null }, 404);
      }
      if (url.includes('bot-a')) {
        return response({ code: 200000, data: { bot_id: 'bot-a', bot_type: 'service', stage: 'online' } });
      }
      // 单查 404 = 未纳管 bot，正常缺席。
      return response({ code: 404000, message: 'Not found', data: null }, 404);
    });

  const result = await queryBotMemberClassifications(['bot-a:42', 'missing-bot']);
  expect(result.get('bot-a:42')).toEqual({ botType: 'service', stage: 'online' });
  expect(result.has('missing-bot')).toBe(false);
  const urls = (fetchMock.mock.calls as [string, RequestInit][]).map(([url]) => String(url));
  expect(urls.filter((url) => url.includes('/classifications/queries'))).toHaveLength(1);
  expect(urls.filter((url) => url.includes('/classification') && !url.includes('queries'))).toHaveLength(2);
  // 降级路径静默：批量 404 与单查 404 的 toast 全部被取消（cancelled 条目留观）。
  const queue = useErrorNotifyStore.getState().queue;
  expect(queue.length).toBeGreaterThan(0);
  expect(queue.every((entry) => entry.cancelled === true)).toBe(true);
});

it('批量结果重复寻址只解析一次（服务端去重，Map 覆盖幂等）', async () => {
  const fetchMock = jest.spyOn(globalThis, 'fetch').mockResolvedValue(
    response({
      code: 200000,
      data: { items: [{ bot_id: 'bot-a', entity_id: '1', bot_type: 'service', stage: 'draft' }] },
    }),
  );
  const result = await queryBotMemberClassifications(['bot-a:1', 'bot-a:1', 'bot-a:1']);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(result.get('bot-a:1')).toEqual({ botType: 'service', stage: 'draft' });
});
