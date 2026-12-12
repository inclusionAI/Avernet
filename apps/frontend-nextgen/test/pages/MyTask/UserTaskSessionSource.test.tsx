/** @jest-environment jsdom */
import type { TaskListItem } from '@/domain/tasks/models';
import { UserTaskSessionSource } from '@/pages/MyTask/components/UserTaskTableCells';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

function makeRecord(overrides: Partial<TaskListItem> = {}): TaskListItem {
  return {
    id: 1,
    task_id: 'task-1',
    source_type: 'bot',
    owner_user_id: 'user-1',
    owner_bot_id: 'bot-1',
    execution_config: { task_type: 'dynamic' },
    task_spec: {
      context: { title: '任务标题', background: '', extend_props: {} },
      goal: { objective: '任务目标', acceptances: [] },
    },
    status: 'DONE',
    gmt_create: '2026-12-11 15:30:06',
    gmt_modified: '2026-12-11 15:57:50',
    ...overrides,
  };
}

describe('UserTaskSessionSource', () => {
  it('优先渲染发起会话名称', () => {
    render(
      <UserTaskSessionSource
        record={makeRecord({
          source_type: 'coop_group',
          execution_config: { task_type: 'dynamic', main_session_name: '产品研发群', source_group_id: 'group-1' },
        })}
      />,
    );

    expect(screen.getByText('产品研发群')).toBeInTheDocument();
  });

  it('名称缺失时回退展示群 ID', () => {
    render(
      <UserTaskSessionSource
        record={makeRecord({
          source_type: 'coop_group',
          execution_config: { task_type: 'dynamic', source_group_id: 'group-2' },
        })}
      />,
    );

    expect(screen.getByText('group-2')).toBeInTheDocument();
  });

  it('无会话记录时展示占位符', () => {
    render(<UserTaskSessionSource record={makeRecord()} />);

    expect(screen.getByText('无会话记录')).toBeInTheDocument();
  });

  it('不依赖原生 title 属性承载完整标识（TC-G006）', () => {
    const { container } = render(
      <UserTaskSessionSource
        record={makeRecord({
          source_type: 'coop_group',
          execution_config: { task_type: 'dynamic', source_group_id: 'group-with-a-very-long-identifier' },
        })}
      />,
    );

    expect(screen.getByText('group-with-a-very-long-identifier')).toBeInTheDocument();
    expect(container.querySelector('[title]')).toBeNull();
  });
});
