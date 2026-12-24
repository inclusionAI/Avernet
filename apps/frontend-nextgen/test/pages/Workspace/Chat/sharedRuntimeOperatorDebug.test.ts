import { supportsSharedRuntimeOperatorDebug } from '@/pages/Workspace/Chat/sharedRuntimeOperatorDebug';
import type { ChatBotView } from '@/services/workspace/botSessionService';

const base: ChatBotView = {
  botId: 'bot-a:owner-a',
  realBotId: 'bot-a',
  ownerId: 'owner-a',
  displayName: '服务 Bot',
  online: true,
  chatable: true,
  botType: 'service',
  callType: 'owner',
};

test.each(['service', 'personal'])('only declared owner-mode %s shared runtimes support operator debugging', (botType) => {
  const bot = { ...base, botType };
  expect(supportsSharedRuntimeOperatorDebug(bot)).toBe(true);
  expect(supportsSharedRuntimeOperatorDebug({ ...bot, callType: 'caller' })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...bot, callType: undefined })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...bot, isFriendBot: true })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...bot, isAgentCodingBot: true })).toBe(false);
});

test('desktop and unknown Bot kinds stay read-only', () => {
  expect(supportsSharedRuntimeOperatorDebug({ ...base, botType: 'desktop' })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...base, botType: undefined })).toBe(false);
});
