import { describe, it, expect, vi } from 'vitest';
import { createTaskPanelController } from '../src/controller/createTaskPanelController';
import type { TaskPanelHost } from '../src/contracts';

const declaration = (id: string) =>
  `<AixUI type="panel" component="taskPanel.TaskLoopView" params='{"taskId":"${id}"}'/>`;

function makeHost(overrides: Partial<TaskPanelHost> = {}): TaskPanelHost {
  return {
    getViewer: () => ({ userId: '283551' }),
    getConversation: () => ({ sessionId: 'agent:main:dingtalk:direct:283551', kind: 'bot', botId: '20260703_8unvfej1:113547' }),
    transport: { requestJson: vi.fn(async () => ({ data: { items: [] } })) },
    history: { readPage: vi.fn(async () => ({ messages: [], nextCursor: null })) },
    artifacts: { readContent: vi.fn(), download: vi.fn() },
    navigate: vi.fn(async () => ({ status: 'ready' as const })),
    captureOrigin: () => 'origin',
    restoreOrigin: vi.fn(async () => ({ status: 'ready' as const })),
    present: vi.fn(),
    preservePanel: vi.fn(),
    recordInteraction: vi.fn(),
    ...overrides,
  };
}

describe('retained history pruning for task panel recovery', () => {
  it('skips a terminal task from before the retained rolling message window even when gmt_modified was refreshed today', async () => {
    const todayMsgTs = Date.parse('2026-12-16T09:00:00');
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? [{ task_id: 'old-done' }]
              : [{
                  task_id: 'old-done',
                  status: 'DONE',
                  owner_bot_id: '20260703_8unvfej1:113547',
                  gmt_create: '2026-12-11 23:50:16',
                  gmt_modified: '2026-12-16 14:23:57',
                }],
          },
        })),
      },
      history: {
        readPage: vi.fn(async () => ({
          messages: [{ id: 'm1', timestamp: todayMsgTs, content: '今天的普通对话' }],
          nextCursor: null,
        })),
      },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({
      sessionId: 'agent:main:dingtalk:direct:283551',
      kind: 'bot',
      botId: '20260703_8unvfej1:113547',
    });
    expect(h.present).not.toHaveBeenCalled();
    expect(c.getSnapshot().activeTaskId).toBeNull();
    expect(c.getSnapshot().recovery.status).toBe('not-found');
    c.dispose();
  });

  it('skips terminal by_session tasks when the session history was completely cleared', async () => {
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? [{ task_id: 'wiped-done' }]
              : [{ task_id: 'wiped-done', status: 'DONE', gmt_create: '2026-12-16 10:00:00' }],
          },
        })),
      },
      history: { readPage: vi.fn(async () => ({ messages: [], nextCursor: null })) },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({ sessionId: 's-empty', kind: 'bot' });
    expect(h.present).not.toHaveBeenCalled();
    expect(c.getSnapshot().recovery.status).toBe('not-found');
    c.dispose();
  });

  it('keeps a recent terminal task without <AixUI> when gmt_create falls within retained messages', async () => {
    const earliestTodayTs = Date.parse('2026-12-16T09:00:00');
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? [{ task_id: 'today-done' }]
              : [{ task_id: 'today-done', status: 'DONE', gmt_create: '2026-12-16 14:10:00' }],
          },
        })),
      },
      history: {
        readPage: vi.fn(async () => ({
          messages: [{ id: 'm1', timestamp: earliestTodayTs, content: '钉钉纯文本对话' }],
          nextCursor: null,
        })),
      },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({ sessionId: 'agent:main:dingtalk:direct:283551', kind: 'bot' });
    expect(h.present).toHaveBeenCalledTimes(1);
    expect(c.getSnapshot().activeTaskId).toBe('today-done');
    c.dispose();
  });

  it('keeps an in-progress RUNNING task even when messages are empty or newer', async () => {
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? [{ task_id: 'active-running' }]
              : [{ task_id: 'active-running', status: 'RUNNING', gmt_create: '2026-12-11 23:50:16' }],
          },
        })),
      },
      history: { readPage: vi.fn(async () => ({ messages: [], nextCursor: null })) },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({ sessionId: 's-running', kind: 'bot' });
    expect(h.present).toHaveBeenCalledTimes(1);
    expect(c.getSnapshot().activeTaskId).toBe('active-running');
    c.dispose();
  });

  it('keeps a terminal task if its <AixUI> declaration is still present in retained messages', async () => {
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? [{ task_id: 'declared-old' }]
              : [{ task_id: 'declared-old', status: 'DONE', gmt_create: '2026-12-10 08:00:00' }],
          },
        })),
      },
      history: {
        readPage: vi.fn(async () => ({
          messages: [{ id: 'm1', timestamp: Date.parse('2026-12-16T09:00:00'), content: declaration('declared-old') }],
          nextCursor: null,
        })),
      },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({ sessionId: 's-declared', kind: 'bot' });
    expect(h.present).toHaveBeenCalledTimes(1);
    expect(c.getSnapshot().activeTaskId).toBe('declared-old');
    c.dispose();
  });

  it('does not open pruned terminal tasks via the scan() list fallback', async () => {
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? []
              : [{
                  task_id: 'fallback-old',
                  status: 'DONE',
                  gmt_create: '2026-12-11 23:50:16',
                  execution_config: { main_session_id: 's-fallback' },
                }],
          },
        })),
      },
      history: { readPage: vi.fn(async () => ({ messages: [], nextCursor: null })) },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({ sessionId: 's-fallback', kind: 'bot' });
    expect(h.present).not.toHaveBeenCalled();
    expect(c.getSnapshot().recovery.status).toBe('not-found');
    c.dispose();
  });

  it('fails open when history read throws during by_session boundary check', async () => {
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? [{ task_id: 't-failopen' }]
              : [{ task_id: 't-failopen', status: 'DONE', gmt_create: '2026-12-11 23:50:16' }],
          },
        })),
      },
      history: {
        readPage: vi.fn(async () => {
          throw new Error('history temporarily unavailable');
        }),
      },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({ sessionId: 's-err', kind: 'bot' });
    expect(h.present).toHaveBeenCalledTimes(1);
    expect(c.getSnapshot().activeTaskId).toBe('t-failopen');
    c.dispose();
  });

  it('resolves :direct:<userId> session owner for cross-viewer inspection and prunes wiped HUNG tasks', async () => {
    const requestJson = vi.fn(async (path: string) => {
      if (path.includes('by_session')) {
        return { data: { items: [{ task_id: 'hung-1' }, { task_id: 'hung-2' }] } };
      }
      if (path.includes('user_id=348028')) {
        return {
          data: {
            items: [
              { task_id: 'hung-1', status: 'HUNG', gmt_create: '2026-12-11 13:56:23' },
              { task_id: 'hung-2', status: 'HUNG', gmt_create: '2026-12-11 13:30:18' },
            ],
          },
        };
      }
      return { data: { items: [] } };
    });
    const h = makeHost({
      getViewer: () => ({ userId: '146836' }),
      getConversation: () => ({ sessionId: 'agent:main:dingtalk:direct:348028', kind: 'bot', botId: '20260703_8unvfej1:113547' }),
      transport: { requestJson },
      history: { readPage: vi.fn(async () => ({ messages: [], nextCursor: null })) },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({
      sessionId: 'agent:main:dingtalk:direct:348028',
      kind: 'bot',
      botId: '20260703_8unvfej1:113547',
    });
    expect(requestJson).toHaveBeenCalledWith(expect.stringContaining('user_id=348028'), expect.any(AbortSignal));
    expect(h.present).not.toHaveBeenCalled();
    expect(c.getSnapshot().activeTaskId).toBeNull();
    expect(c.getSnapshot().recovery.status).toBe('not-found');
    c.dispose();
  });

  it('prunes REVIEWING tasks when the session history was cleared', async () => {
    const h = makeHost({
      transport: {
        requestJson: vi.fn(async (path) => ({
          data: {
            items: path.includes('by_session')
              ? [{ task_id: 'reviewing-old' }]
              : [{ task_id: 'reviewing-old', status: 'REVIEWING', gmt_create: '2026-12-11 13:56:23' }],
          },
        })),
      },
      history: { readPage: vi.fn(async () => ({ messages: [], nextCursor: null })) },
    });
    const c = createTaskPanelController(h);
    await c.enterConversation({ sessionId: 's-reviewing', kind: 'bot' });
    expect(h.present).not.toHaveBeenCalled();
    expect(c.getSnapshot().recovery.status).toBe('not-found');
    c.dispose();
  });
});
