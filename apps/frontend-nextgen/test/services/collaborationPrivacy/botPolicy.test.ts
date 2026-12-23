import { backendRequest } from '@/services/backendApi/httpClient';
import { getBotPolicy, patchBotPolicy } from '@/services/collaborationPrivacy/botPolicy';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

jest.mock('@/services/backendApi/httpClient');

const api = jest.mocked(backendRequest);
const policyPath = '/openapi/v1/collaboration/bots/b%3A1/policy';

function success(value: unknown, botId = 'b:1') {
  return { code: 20000, data: { bot_id: botId, allow_public_workflow_usage: value } } as never;
}

beforeEach(() => {
  jest.clearAllMocks();
});

describe('botPolicy', () => {
  it('preserves explicit false and never uses the ordinary Bot API', async () => {
    api.mockResolvedValue(success(false));
    await expect(getBotPolicy('b:1')).resolves.toBe(false);
    await expect(patchBotPolicy('b:1', false)).resolves.toBe(false);
    expect(api).toHaveBeenCalledTimes(2);
    expect(api).toHaveBeenLastCalledWith(
      policyPath,
      expect.objectContaining({
        method: 'PATCH',
        injectUserId: false,
        data: { allow_public_workflow_usage: false },
      }),
    );
  });

  it('loads through the exact policy GET with no body, no user_id and no retry', async () => {
    api.mockResolvedValue(success(true));
    const controller = new AbortController();

    await expect(getBotPolicy('b:1', controller.signal)).resolves.toBe(true);

    expect(api).toHaveBeenCalledTimes(1);
    const [path, options] = api.mock.calls[0];
    expect(path).toBe(policyPath);
    expect(options).toMatchObject({
      method: 'GET',
      injectUserId: false,
      retryOnTransient: false,
      suppressErrorNotification: true,
      signal: controller.signal,
    });
    expect(options).not.toHaveProperty('data');
    expect(options).not.toHaveProperty('params');
  });

  it('accepts the legacy six-digit success dialect but still echoes the exact id', async () => {
    api.mockResolvedValue({ code: 200000, data: { bot_id: 'b:1', allow_public_workflow_usage: true } } as never);
    await expect(getBotPolicy('b:1')).resolves.toBe(true);
  });

  it('propagates transport failures instead of turning them into false', async () => {
    api.mockRejectedValue(new Error('network down'));
    await expect(getBotPolicy('b:1')).rejects.toThrow('network down');
    await expect(patchBotPolicy('b:1', false)).rejects.toThrow('network down');
  });

  it('rejects a business failure envelope even when it carries a boolean payload', async () => {
    api.mockResolvedValue({ code: 50000, message: 'boom', data: { bot_id: 'b:1', allow_public_workflow_usage: false } } as never);
    await expect(getBotPolicy('b:1')).rejects.toThrow('无法确认授权状态');
  });

  it('rejects a missing boolean key so a failed read is never treated as false', async () => {
    api.mockResolvedValue({ code: 20000, data: { bot_id: 'b:1' } } as never);
    await expect(getBotPolicy('b:1')).rejects.toThrow('无法确认授权状态');
  });

  it('rejects a response whose bot_id does not exactly echo the requested id', async () => {
    api.mockResolvedValue(success(true, 'b:1:other'));
    await expect(getBotPolicy('b:1')).rejects.toThrow('无法确认授权状态');
  });

  it('rejects stringly-typed booleans instead of coercing them', async () => {
    api.mockResolvedValue(success('false'));
    await expect(getBotPolicy('b:1')).rejects.toThrow('无法确认授权状态');
    api.mockResolvedValue(success(0));
    await expect(patchBotPolicy('b:1', false)).rejects.toThrow('无法确认授权状态');
  });

  it('surfaces cancellation and never retries the sensitive PATCH', async () => {
    const abortError = new DOMException('Aborted', 'AbortError');
    api.mockRejectedValue(abortError);
    const controller = new AbortController();

    await expect(patchBotPolicy('b:1', true, controller.signal)).rejects.toBe(abortError);

    expect(api).toHaveBeenCalledWith(
      policyPath,
      expect.objectContaining({
        method: 'PATCH',
        signal: controller.signal,
        retryOnTransient: false,
        data: { allow_public_workflow_usage: true },
      }),
    );
  });

  it('repeats independent reads without caching the value', async () => {
    api.mockResolvedValueOnce(success(false)).mockResolvedValueOnce(success(true));

    await expect(getBotPolicy('b:1')).resolves.toBe(false);
    await expect(getBotPolicy('b:1')).resolves.toBe(true);
    expect(api).toHaveBeenCalledTimes(2);
    expect(api).toHaveBeenNthCalledWith(1, policyPath, expect.objectContaining({ method: 'GET' }));
    expect(api).toHaveBeenNthCalledWith(2, policyPath, expect.objectContaining({ method: 'GET' }));
  });
});
