import {
  createTodoUsageEventId,
  resetTodoUsageEntryStateForTests,
  shouldRecordPageEntry,
} from '@/domain/todos/usageTracking';

describe('todo usage tracking guards', () => {
  beforeEach(() => {
    resetTodoUsageEntryStateForTests();
  });

  it('不计浏览器刷新后的首次页面进入', () => {
    expect(shouldRecordPageEntry('reload')).toBe(false);
    // 之后的 SPA 导航是真实重新进入，必须计数。
    expect(shouldRecordPageEntry('reload')).toBe(true);
  });

  it('首次正常打开和后续导航都计数', () => {
    expect(shouldRecordPageEntry('navigate')).toBe(true);
    expect(shouldRecordPageEntry('navigate')).toBe(true);
    expect(shouldRecordPageEntry('back_forward')).toBe(true);
  });

  it('生成可幂等重试的客户端事件 ID', () => {
    const first = createTodoUsageEventId();
    const second = createTodoUsageEventId();
    expect(first).toMatch(/^todouse_[a-z0-9_]+$/);
    expect(first).not.toBe(second);
  });
});
