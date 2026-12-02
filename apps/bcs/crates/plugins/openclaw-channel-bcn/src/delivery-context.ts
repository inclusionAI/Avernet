import { AsyncLocalStorage } from 'node:async_hooks';
import { handleChatSend, resolveBcsSessionIdFromSessionKey } from './inbound-handler.js';
import type { ChatSendParams } from './types.js';

interface BcsDelivery {
  sessionId: string;
  recipient: string;
}

// Prompt hooks can run concurrently for different channels, accounts and turns.
const activeDelivery = new AsyncLocalStorage<BcsDelivery | undefined>();

export function dispatchBcsChatSend(...args: Parameters<typeof handleChatSend>): Promise<void> {
  const [ request, client ] = args;
  const params = request.params as Partial<ChatSendParams> | undefined;
  const sessionId = params?.bcs_session_id;
  const recipient = params?.session_context?.recipient;
  const delivery = typeof sessionId === 'string' && sessionId.trim() && recipient && recipient === client.botUuid
    ? { sessionId: sessionId.trim(), recipient } : undefined;
  return activeDelivery.run(delivery, () => handleChatSend(...args));
}

export function bcsDeliveryPrompt(sessionKey?: string): { prependContext: string } | undefined {
  const delivery = activeDelivery.getStore();
  if (!delivery || !sessionKey || resolveBcsSessionIdFromSessionKey(sessionKey) !== delivery.sessionId) return;
  return {
    prependContext: [
      '<GroupContext>',
      `GroupContext.session_id: ${JSON.stringify(delivery.sessionId)}`,
      `GroupContext.recipient: ${JSON.stringify(delivery.recipient)}`,
      '你的身份是上述 recipient。它是本次 BCS 投递的正式 Bot ID，已与 bot.connect 返回的 bot_uuid 核对，可以与显示名相同。',
      '</GroupContext>',
    ].join('\n'),
  };
}
