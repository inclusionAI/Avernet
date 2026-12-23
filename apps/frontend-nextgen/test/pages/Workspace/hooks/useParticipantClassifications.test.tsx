/** @jest-environment jsdom */
import { useParticipantClassifications } from '@/pages/Workspace/hooks/useParticipantClassifications';
import { queryBotMemberClassifications } from '@/services/workspace/botClassificationService';
import type { ParticipantView } from '@/domain/collaboration';
import { beforeEach, expect, it, jest } from '@jest/globals';
import { renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/workspace/botClassificationService');
const query = jest.mocked(queryBotMemberClassifications);
beforeEach(() => query.mockReset());

const bot = (actorId: string, extra: Partial<ParticipantView> = {}): ParticipantView => ({
  actorId,
  kind: 'bot',
  name: actorId,
  role: 'member',
  mode: 'auto',
  ...extra,
});
const human = (actorId: string): ParticipantView => ({
  actorId: `human_${actorId}`,
  kind: 'human',
  name: actorId,
  role: 'member',
  mode: 'present',
});

/** 等待微任务队列排空（hook 的 promise 链两跳内收敛）。 */
async function act_flush() {
  await new Promise((resolve) => {
    setTimeout(resolve, 0);
  });
}

it('一次批量请求覆盖面板内全部 bot 成员，human 不过接口', async () => {
  query.mockResolvedValue(
    new Map([
      ['bot-a', { botType: 'service', stage: 'verify' }],
      ['bot-b:1', { botType: 'service', stage: 'online' }],
    ]),
  );
  const { result } = renderHook(() =>
    useParticipantClassifications([bot('bot-a'), bot('bot-b:1'), human('alice'), bot('bot-a')]),
  );

  await waitFor(() => expect(result.current.get('bot-a')).toEqual({ botType: 'service', stage: 'verify' }));
  // 同集合内的重复成员引用收敛为一次查询（hook 输入按 actorId 去重）。
  expect(query).toHaveBeenCalledTimes(1);
  const [queriedIds] = query.mock.calls[0] as [string[]];
  expect(queriedIds).toEqual(['bot-a', 'bot-b:1']);
});

it('成员集合变化（切换群/会话）触发重取，过期响应丢弃', async () => {
  let resolveFirst!: (value: Map<string, { botType: 'service'; stage?: string | null }>) => void;
  query.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveFirst = resolve;
      }),
  );
  query.mockResolvedValueOnce(new Map([['bot-next', { botType: 'service', stage: 'draft' }]]));

  const { result, rerender } = renderHook(
    ({ participants }) => useParticipantClassifications(participants),
    { initialProps: { participants: [bot('bot-old')] as ParticipantView[] } },
  );
  // 切换成员集合：旧 promise 尚未返回，重取新集合。
  rerender({ participants: [bot('bot-next')] });
  await waitFor(() => expect(result.current.get('bot-next')?.stage).toBe('draft'));

  // 旧响应迟到：token 已失效，不得写入（bot-old 不出现在 Map）。
  await Promise.resolve();
  resolveFirst(new Map([['bot-old', { botType: 'service', stage: 'online' }]]));
  await act_flush();
  expect(result.current.has('bot-old')).toBe(false);
  // 两次集合各一次批量。
  expect(query).toHaveBeenCalledTimes(2);
});

it('无 bot 成员时不清发请求，Map 保持上次空态', async () => {
  const { result } = renderHook(() => useParticipantClassifications([human('bob')]));
  expect(query).not.toHaveBeenCalled();
  expect(result.current.size).toBe(0);

  const { result: empty } = renderHook(() => useParticipantClassifications([]));
  expect(query).not.toHaveBeenCalled();
  expect(empty.current.size).toBe(0);
});

it('查询抛错时保留上一次结果（cov‐fallback 已在 service 层静默）', async () => {
  query.mockResolvedValueOnce(new Map([['bot-a', { botType: 'service', stage: 'verify' }]]));
  const { result, rerender } = renderHook(
    ({ participants }) => useParticipantClassifications(participants),
    { initialProps: { participants: [bot('bot-a')] as ParticipantView[] } },
  );
  await waitFor(() => expect(result.current.get('bot-a')?.stage).toBe('verify'));

  query.mockRejectedValueOnce(new Error('boom'));
  rerender({ participants: [bot('bot-a'), bot('bot-c')] });
  await act_flush();
  // 上次结果不被清空；bot-c 保守缺省（调用方按无徽标处理）。
  expect(result.current.get('bot-a')?.stage).toBe('verify');
  expect(result.current.has('bot-c')).toBe(false);
});

