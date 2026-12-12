import {
  getUserTaskAcceptanceText,
  getUserTaskGoal,
  getUserTaskSessionSource,
  getUserTaskTitle,
  matchUserTaskScope,
} from '@/pages/MyTask/userTaskUtils';
import { describe, expect, it } from '@jest/globals';

describe('MyTask status compatibility', () => {
  it('列表筛选兼容旧运行时状态', () => {
    expect(matchUserTaskScope('HUNG', 'progress')).toBe(true);
    expect(matchUserTaskScope('PENDING', 'progress')).toBe(true);
    expect(matchUserTaskScope('RUNNING', 'progress')).toBe(true);
    expect(matchUserTaskScope('DONE', 'done')).toBe(true);
    expect(matchUserTaskScope('FAILED', 'failed')).toBe(true);
    expect(matchUserTaskScope('CANCELLED', 'cancelled')).toBe(true);
    expect(matchUserTaskScope('HUNG', 'done')).toBe(false);
  });
});

describe('MyTask task column text', () => {
  it('任务标题优先读取 context.title', () => {
    expect(
      getUserTaskTitle({
        task_id: 'task-1',
        task_spec: {
          context: { title: '上下文标题' },
          metadata: { title: '旧标题' },
        },
      }),
    ).toBe('上下文标题');
  });

  it('目标字段只取 goal.objective', () => {
    expect(
      getUserTaskGoal({
        task_spec: {
          metadata: { instruction: '不应展示的 instruction' },
          goal: { objective: '任务目标' },
        },
      }),
    ).toBe('任务目标');
  });

  it('验收标准支持多项内容并合并展示', () => {
    expect(
      getUserTaskAcceptanceText({
        task_spec: {
          goal: {
            acceptances: [{ description: '结果可复现' }, { acceptance: '输出结论' }],
          },
        },
      }),
    ).toBe('结果可复现；输出结论');
  });

  it('缺少目标时显示占位符', () => {
    expect(getUserTaskGoal({ task_spec: { metadata: { instruction: '任务描述' } } })).toBe('—');
  });
});

describe('MyTask session source label', () => {
  it('发起会话名称优先于群 ID', () => {
    expect(
      getUserTaskSessionSource({
        source_type: 'coop_group',
        execution_config: { main_session_name: '产品研发群', source_group_id: 'group-1' },
      }),
    ).toMatchObject({ label: '产品研发群', groupId: 'group-1', isGroup: true });
  });

  it('名称缺失时回退群 ID，并从 bcs_grp 会话推导群 ID', () => {
    expect(
      getUserTaskSessionSource({
        source_type: 'bot',
        execution_config: { main_session_id: 'bcs_grp_group-2:3' },
      }),
    ).toMatchObject({ label: 'bcs_grp_group-2', groupId: 'bcs_grp_group-2', isGroup: true });
  });

  it('历史记录从 teamclaw_context 兜底读取群标识', () => {
    expect(
      getUserTaskSessionSource({
        source_type: 'coop_group',
        execution_config: {},
        task_spec: { context: { extend_props: { teamclaw_context: { source_group_id: 'legacy-group' } } } },
      }).label,
    ).toBe('legacy-group');
  });

  it('仅有 source_group_id 的历史行按群识别，即使 source_type=bot 且无 bcs_grp 会话', () => {
    expect(
      getUserTaskSessionSource({
        source_type: 'bot',
        execution_config: { source_group_id: 'group-only' },
      }),
    ).toMatchObject({ label: 'group-only', groupId: 'group-only', isGroup: true });
  });

  it('无会话/群记录时展示占位符', () => {
    expect(getUserTaskSessionSource({ source_type: 'bot', execution_config: {} }).label).toBe('无会话记录');
  });
});
