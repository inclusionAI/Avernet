import {
  DEFAULT_TODO_PAGE_SIZE,
  TODO_PAGE_SIZE_OPTIONS,
  readTodoListRouteState,
  todoListRouteSearch,
} from '@/pages/Lab/Todos/todoListQuery';

describe('todoListQuery 每页条数', () => {
  it('支持 10 / 20 / 50 三档', () => {
    expect([...TODO_PAGE_SIZE_OPTIONS]).toEqual([10, 20, 50]);
  });

  it.each([10, 20, 50])('读取支持列表内的每页条数 %s', (pageSize) => {
    expect(readTodoListRouteState(`?page_size=${pageSize}`).pageSize).toBe(pageSize);
  });

  it.each(['15', '999', '0', '-1', 'abc', ''])('非法每页条数 %s 回退为默认 10', (value) => {
    const state = readTodoListRouteState(`?page_size=${value}`);
    expect(state.pageSize).toBe(DEFAULT_TODO_PAGE_SIZE);
    expect(state.pageSize).toBe(10);
  });

  it('默认档位不写入路由，非默认档位写入 page_size', () => {
    expect(todoListRouteSearch({ page: 1, pageSize: 10, keyword: '' })).toBe('');
    expect(todoListRouteSearch({ page: 1, pageSize: 20, keyword: '' })).toBe('?page_size=20');
    expect(todoListRouteSearch({ page: 2, pageSize: 50, keyword: ' 会议 ' })).toBe(
      '?keyword=%E4%BC%9A%E8%AE%AE&page=2&page_size=50',
    );
  });
});
