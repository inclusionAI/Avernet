import { callerConversationRuntimeService } from '@/services/workspace/callerConversationRuntimeService';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { BackendRequestError } from '@/services/backendApi/httpClient';

const bot: ChatBotView = {
  botId: 'bot', realBotId: 'bot', ownerId: 'owner', displayName: 'Bot',
  online: true, chatable: true, botType: 'service', engine: 'openclaw', callType: 'caller',
};
const signal = new AbortController().signal;

afterEach(() => jest.restoreAllMocks());

function conflict() {
  return jest.spyOn(globalThis, 'fetch').mockResolvedValue({
    ok: false,
    status: 409,
    headers: new Headers({ 'content-type': 'application/json' }),
    json: async () => ({ code: 409000, message: 'Container is not in a valid state for this operation' }),
  } as Response);
}

it('observes the normalized caller independently of the Bot owner', async () => {
  const fetch = jest.spyOn(globalThis, 'fetch').mockResolvedValue(
    Response.json({ code: 200000, data: { exists: true, alive: true, preparing: false } }),
  );
  await callerConversationRuntimeService.observe(bot, 'human_900003', signal);
  const url = new URL(String(fetch.mock.calls[0][0]), 'https://example.test');
  expect(url.searchParams.get('user_id')).toBe('900003');
  expect(url.searchParams.get('owner_id')).toBe('owner');
});

it('reports an unaccepted restart when the submission endpoint returns conflict', async () => {
  const fetch = conflict();
  await expect(callerConversationRuntimeService.recover(bot, 'user', false, signal))
    .resolves.toEqual({ data: { ready: false, retrySubmission: true } });
  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining('poll=false'), expect.objectContaining({ method: 'POST' }),
  );
});

it('does not interpret a failed progress request as an unaccepted submission', async () => {
  conflict();
  await expect(callerConversationRuntimeService.recover(bot, 'user', true, signal))
    .rejects.toBeInstanceOf(BackendRequestError);
});
