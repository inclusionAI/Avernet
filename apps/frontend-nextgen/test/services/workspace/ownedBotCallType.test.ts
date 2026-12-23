/** @jest-environment jsdom */
import { listBots } from '@/services/backendApi/bots/botController';
import { botSessionService } from '@/services/workspace/botSessionService';

jest.mock('@/services/backendApi/bots/botController', () => ({ listBots: jest.fn() }));
const list = jest.mocked(listBots);

const ownedDto = (overrides: Record<string, unknown> = {}) => ({
  bot_id: 'owned:u1',
  bot_name: 'Owned Bot',
  bot_desc: '',
  bot_type: 'service',
  status: 'ACTIVE',
  engine: 'openclaw',
  entity_id: 'u1',
  owner_id: 'u1',
  ...overrides,
});

beforeEach(() => {
  list.mockReset();
});

test('owned Bot views carry call_type from the directory listing', async () => {
  list.mockResolvedValue({ code: 200000, data: { items: [ownedDto({ call_type: 'caller' })], total: 1 } } as never);
  const result = await botSessionService.listOwnedBots('human_u1');
  expect(result.ok).toBe(true);
  expect(result.ok && result.data[0].callType).toBe('caller');
});

test('owned Bot views leave callType undefined when the listing omits call_type', async () => {
  list.mockResolvedValue({ code: 200000, data: { items: [ownedDto()], total: 1 } } as never);
  const result = await botSessionService.listOwnedBots('human_u1');
  expect(result.ok).toBe(true);
  expect(result.ok && result.data[0].callType).toBeUndefined();
});
