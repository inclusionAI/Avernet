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

test('only a declared owner-mode shared service runtime supports operator debugging', () => {
  expect(supportsSharedRuntimeOperatorDebug(base)).toBe(true);
  expect(supportsSharedRuntimeOperatorDebug({ ...base, callType: 'caller' })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...base, callType: undefined })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...base, botType: 'personal' })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...base, isFriendBot: true })).toBe(false);
  expect(supportsSharedRuntimeOperatorDebug({ ...base, isAgentCodingBot: true })).toBe(false);
});
