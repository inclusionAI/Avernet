import { listBotPins, setBotPin } from '@/services/backendApi/bots/botPinController';
import { orderByPins } from '@/hooks/useBotPins';
import { afterEach, describe, expect, jest, test } from '@jest/globals';

const response = (data: unknown = null) =>
  Promise.resolve({
    ok: true,
    headers: new Headers({ 'content-type': 'application/json' }),
    json: async () => ({ code: 200000, message: 'OK', data, request_id: 'trace' }),
  } as Response);

describe('bot pin contract', () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  test('reads one independent pin list for the scoped user', async () => {
    const spy = jest.spyOn(globalThis, 'fetch').mockImplementation(() =>
      response({ scope: 'conversation:managed', max_pins: 5, items: [] }),
    );
    await listBotPins('conversation:managed');
    expect(spy).toHaveBeenCalledWith(
      '/openapi/v1/bots/pins?scope=conversation%3Amanaged',
      expect.objectContaining({ method: 'GET' }),
    );
  });

  test('writes an idempotent pin state with the scope in the body', async () => {
    const spy = jest.spyOn(globalThis, 'fetch').mockImplementation(() =>
      response({ bot_id: 'bot-1', scope: 'space:12', pinned: true, sort_order: 1 }),
    );
    await setBotPin('space:12', 'bot-1', true);
    expect(spy).toHaveBeenCalledWith(
      '/openapi/v1/bots/pins/bot-1',
      expect.objectContaining({
        method: 'PUT',
        body: JSON.stringify({ scope: 'space:12', pinned: true }),
      }),
    );
  });

  test('orderByPins keeps pin order first and the rest in server order', () => {
    const items = [{ id: 'a' }, { id: 'b' }, { id: 'c' }, { id: 'd' }];
    expect(orderByPins(items, ['d', 'b'], (item) => item.id).map((item) => item.id)).toEqual([
      'd',
      'b',
      'a',
      'c',
    ]);
  });

  test('orderByPins is a no-op when nothing is pinned', () => {
    const items = [{ id: 'a' }, { id: 'b' }];
    expect(orderByPins(items, [], (item) => item.id)).toBe(items);
  });
});
