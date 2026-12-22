import type { TaskListItem } from '@/domain/tasks/models';
import { normalizeMyTaskPage, resolveTaskFinishTime, sortTaskItemsByFinishTime } from '@/services/myTask';

function item(taskId: string, status: TaskListItem['status'], gmtModified: string): TaskListItem {
  return {
    id: 1,
    task_id: taskId,
    source_type: 'bot',
    owner_user_id: 'U-1',
    owner_bot_id: 'B-1',
    execution_config: { task_type: 'dynamic' },
    task_spec: { context: { title: taskId, background: '', extend_props: {} }, goal: { objective: '', acceptances: [] } },
    status,
    gmt_create: '2026-08-22T09:00:00+08:00',
    gmt_modified: gmtModified,
  };
}

describe('myTask finish-time ordering', () => {
  it('只有已完成任务（产品态 DONE）才有完成时间', () => {
    expect(resolveTaskFinishTime(item('done', 'DONE', '2026-08-22T10:00:00+08:00'))).toBe(
      '2026-08-22T10:00:00+08:00',
    );
    expect(resolveTaskFinishTime(item('running', 'EXECUTING', '2026-08-22T11:00:00+08:00'))).toBeNull();
    expect(resolveTaskFinishTime(item('failed', 'FAILED', '2026-08-22T12:00:00+08:00'))).toBeNull();
  });

  it('完成时间降序且未完成置底', () => {
    const records = [
      item('running', 'EXECUTING', '2026-08-22T13:00:00+08:00'),
      item('done-old', 'DONE', '2026-08-22T10:00:00+08:00'),
      item('done-new', 'DONE', '2026-08-22T12:00:00+08:00'),
      item('pending', 'DEFINED', '2026-08-22T09:00:00+08:00'),
    ];

    expect(sortTaskItemsByFinishTime(records).map((record) => record.task_id)).toEqual([
      'done-new',
      'done-old',
      'running',
      'pending',
    ]);
  });

  it('数组形态响应按完成时间排序后再分页', () => {
    const records = [
      item('running', 'EXECUTING', '2026-08-22T13:00:00+08:00'),
      item('done-new', 'DONE', '2026-08-22T12:00:00+08:00'),
      item('done-old', 'DONE', '2026-08-22T10:00:00+08:00'),
    ];

    const page = normalizeMyTaskPage(records, 1, 2, 'finish_time');

    expect(page.items.map((record) => record.task_id)).toEqual(['done-new', 'done-old']);
    expect(page.total).toBe(3);
  });
});
