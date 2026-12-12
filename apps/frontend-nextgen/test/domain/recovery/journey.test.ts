import { recoveryJourney } from '@/domain/recovery/journey';
import type { RecoveryEvent, RecoveryTask } from '@/domain/recovery/types';
import { describe, expect, it } from '@jest/globals';

const task: RecoveryTask = {
  taskId: 'recovery-test',
  status: 'completed',
  phase: 'verify',
  canOperate: false,
  request: {
    target: { bot_id: 'test', entity_id: 'test-owner', env: 'prod', engine: 'OC' },
    session_key: 'agent:main:test',
    event_id: 'test-diagnosis',
    diagnosis: '无法完成原任务。',
  },
  plan: null,
  judgment: null,
  timeline: [],
};
function event(
  event_id: string,
  kind: string,
  at_ms: number,
  payload: RecoveryEvent['payload'],
  summary = '',
): RecoveryEvent {
  return { event_id, kind, at_ms, payload, summary, actor: 'agent' };
}

function guidance(key = 'sent-once', at = 2) {
  return event(key, 'operation', at, {
    tool_name: 'retry_message',
    status: 'succeeded',
    result: { status: 'accepted', delivery_key: key, message: '请从原任务继续处理。' },
  });
}

describe('recovery handling history', () => {
  it('only upgrades accepted guidance when the same message is confirmed', () => {
    const sent = event('sent', 'operation', 2, {
      tool_name: 'retry_message',
      status: 'succeeded',
      result: { status: 'accepted', delivery_key: 'sent-once', message: '请从原任务继续处理。' },
    });
    const observation = (key: string) =>
      event('outcome', 'observation', 3, {
        judgment: {
          delivery: 'confirmed',
          effect: 'recovered',
          summary: `## 触达\n\n已找到 ${key}。\n\n## 效果\n\n原任务已恢复。`,
        },
      });
    expect(recoveryJourney({ ...task, timeline: [sent, observation('a-different-message')] })[0].status).toBe(
      '待确认送达',
    );
    const entries = recoveryJourney({ ...task, timeline: [sent, observation('sent-once')] });
    expect(entries.map(({ title, status }) => [title, status])).toEqual([
      ['向 Bot 发送恢复指引', '已送达'],
      ['核验原任务', '已恢复'],
    ]);
  });

  it('uses a matching read receipt even when the verification report has a different heading', () => {
    const read = event('read', 'operation', 3, {
      tool_name: 'session_read',
      status: 'succeeded',
      result: { delivery_confirmed: true, delivery_key: 'sent-once' },
    });
    const observation = event('outcome', 'observation', 4, {
      judgment: {
        delivery: 'confirmed',
        effect: 'recovered',
        summary: '## 触达确认\n\n本次重试消息 sent-once 已进入原会话。\n\n## 业务效果\n\n原任务已恢复。',
      },
    });
    expect(recoveryJourney({ ...task, timeline: [guidance(), read, observation] })[0]).toMatchObject({
      title: '向 Bot 发送恢复指引',
      status: '已送达',
    });
  });

  it('confirms delivery from the read receipt without waiting for an observation report', () => {
    const read = event('read', 'operation', 3, {
      tool_name: 'session_read',
      status: 'succeeded',
      result: { delivery_confirmed: true, delivery_key: 'sent-once' },
    });
    expect(recoveryJourney({ ...task, timeline: [guidance(), read] })[0].status).toBe('已送达');
  });

  it.each([
    {
      name: 'another message',
      at: 3,
      tool: 'session_read',
      status: 'succeeded',
      result: { delivery_confirmed: true, delivery_key: 'another' },
    },
    {
      name: 'an earlier read',
      at: 1,
      tool: 'session_read',
      status: 'succeeded',
      result: { delivery_confirmed: true, delivery_key: 'sent-once' },
    },
    {
      name: 'an unconfirmed read',
      at: 3,
      tool: 'session_read',
      status: 'succeeded',
      result: { delivery_confirmed: false, delivery_key: 'sent-once' },
    },
    {
      name: 'a failed read',
      at: 3,
      tool: 'session_read',
      status: 'failed',
      result: { delivery_confirmed: true, delivery_key: 'sent-once' },
    },
    {
      name: 'a missing message key',
      at: 3,
      tool: 'session_read',
      status: 'succeeded',
      result: { delivery_confirmed: true },
    },
    {
      name: 'another tool',
      at: 3,
      tool: 'runtime_inspect',
      status: 'succeeded',
      result: { delivery_confirmed: true, delivery_key: 'sent-once' },
    },
  ])('does not confirm guidance using $name', ({ at, tool, status, result }) => {
    const read = event('read', 'operation', at, { tool_name: tool, status, result });
    expect(recoveryJourney({ ...task, timeline: [guidance(), read] })[0].status).toBe('待确认送达');
  });

  it('only confirms the matching guidance when multiple messages were sent', () => {
    const read = event('read', 'operation', 5, {
      tool_name: 'session_read',
      status: 'succeeded',
      result: { delivery_confirmed: true, delivery_key: 'second' },
    });
    const entries = recoveryJourney({ ...task, timeline: [guidance('first', 2), guidance('second', 4), read] });
    expect(entries.map((entry) => entry.status)).toEqual(['待确认送达', '已送达']);
  });

  it('records user continuation separately from recovery and hides investigation reads', () => {
    const read = event('read', 'operation', 2, { tool_name: 'session_read', status: 'succeeded' });
    const stopped = event(
      'terminated',
      'termination',
      3,
      { completion_reason: 'user_continued' },
      '用户新消息：「请按只读方式再查一次。」',
    );
    const events = recoveryJourney({ ...task, completionReason: 'user_continued', timeline: [read, stopped] });
    expect(events).toHaveLength(1);
    expect(events[0]).toMatchObject({
      title: '用户续聊，自愈让路',
      status: '已退出',
      details: [{ label: '用户续聊原文', body: '请按只读方式再查一次。' }],
    });
  });

  it('retains legacy message events and the terminal Owner handoff in their real order', () => {
    const sent = event('legacy', 'message', 2, {
      result: {
        status: 'accepted',
        delivery_key: 'legacy-message',
        message: '权限恢复后继续查询。',
      },
    });
    const handoff = event('handoff', 'termination', 3, { completion_reason: 'owner_handoff' }, '检索服务仍不可用。');
    const entries = recoveryJourney({ ...task, completionReason: 'owner_handoff', timeline: [handoff, sent] });
    expect(entries.map((item) => item.title)).toEqual(['向 Bot 发送恢复指引', '转交 Owner']);
    expect(entries[0]).toMatchObject({ originalMessage: '权限恢复后继续查询。', status: '待确认送达' });
    expect(entries[1]).toMatchObject({ status: '自愈已结束', link: { target: 'owner-cooperation' } });
  });

  it('shows one message action when legacy and audit records describe the same delivery', () => {
    const legacy = event('legacy', 'message', 2, { result: { status: 'accepted', delivery_key: 'sent-once' } });
    const entries = recoveryJourney({ ...task, timeline: [legacy, guidance()] });
    expect(entries).toHaveLength(1);
    expect(entries[0].id).toBe('sent-once');
  });

  it('does not mark a confirmed historical Owner request as still pending', () => {
    const entries = recoveryJourney({
      ...task,
      ownerRequest: {
        requestId: 'request',
        status: 'confirmed',
        createdAtMs: 1,
        summary: '原权限问题已处理。',
        instructions: '开通调用权限。',
        feedback: { text: '权限已恢复。', atMs: 2 },
      },
    });
    expect(entries).toHaveLength(1);
    expect(entries[0].progress?.state).toBe('已处理');
  });

  it('reads the producer legacy RecoveryResult delivery receipt and matches its read proof', () => {
    const legacy = event('legacy', 'message', 2, {
      result: {
        event_id: 'diagnosis',
        delivery: {
          status: 'accepted',
          delivery_key: 'legacy-key',
          result_text: '投递已受理。',
        },
      },
    });
    const read = event('read', 'operation', 3, {
      tool_name: 'session_read',
      status: 'succeeded',
      result: { delivery_key: 'legacy-key', delivery_confirmed: true },
    });
    const entries = recoveryJourney({ ...task, timeline: [legacy, read] });
    expect(entries).toHaveLength(1);
    expect(entries[0]).toMatchObject({ status: '已送达', originalMessage: '' });
    expect(recoveryJourney({ ...task, timeline: [legacy] })[0].status).toBe('待确认送达');
    expect(recoveryJourney({ ...task, timeline: [legacy, guidance('legacy-key', 3)] })).toHaveLength(1);
  });

  it('preserves an actual failure in a nested legacy delivery receipt', () => {
    const legacy = event('legacy', 'message', 2, {
      result: {
        delivery: {
          status: 'failed',
          delivery_key: 'legacy-key',
          error: '投递通道不可用。',
          result_text: '失败回执。',
        },
      },
    });
    expect(recoveryJourney({ ...task, timeline: [legacy] })[0]).toMatchObject({
      status: '发送失败',
      body: '投递通道不可用。',
      originalMessage: '',
      tone: 'failed',
    });
  });
});
