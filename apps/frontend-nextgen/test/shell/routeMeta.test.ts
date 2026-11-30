import { extendCapabilities } from '@/capabilities';
import { getMergedNavigationItems, navigationItems } from '@/shell/navigation';
import { getMergedRouteMetas, getRouteMeta, routeMetaList } from '@/shell/routeMeta';
import { describe, expect, it } from '@jest/globals';
import { Compass, Sparkles } from 'lucide-react';

// getMergedNavigationItems 只承载产品侧栏的 collab / bot 两个分组。
// 无导航位页面继续保留 route meta 与直接 URL 访问能力。
// 注意：extendCapabilities 合并后无法恢复，故越靠后的用例携带越多的 capability override，
// 默认形态用例一律置前，internal 注入 override 用例按依赖顺序排列。

describe('routeMeta 路由归属契约', () => {
  it('智能进化所有详情和创建路径共用一个导航入口', () => {
    for (const path of [
      '/evolution-factory',
      '/evolution-factory/new',
      '/evolution-factory/tasks/task-1',
      '/evolution-factory/domains/owner/domain',
      '/evolution-factory/bench/runs/run-1',
    ]) {
      expect(getRouteMeta(path)?.navKey).toBe('evolution-factory');
    }
  });
  it('任务护航提供独立页面标题及 navKey，保留公共管理分组', () => {
    expect(getRouteMeta('/evolution-factory/task-escort')).toEqual({
      path: '/evolution-factory/task-escort',
      title: '任务护航',
      section: 'bot',
      navKey: 'task-escort',
      openCore: true,
    });
    expect(getRouteMeta('/evolution-factory/task-escort/detail')?.navKey).toBe('task-escort');
    expect(getRouteMeta('/evolution-factory/task-escort-other')?.navKey).toBe('evolution-factory');
    expect(getRouteMeta('/evolution-factory')?.title).toBe('智能进化');
  });

  it('对话 / 协作群路由按约定落位（navKey + 标题），默认 capability 注入为空时合并结果=基线', () => {
    expect(getRouteMeta('/workspace/chat')?.navKey).toBe('conversation');
    expect(getRouteMeta('/workspace/chat')?.title).toBe('对话');
    expect(getRouteMeta('/workspace/collaboration')?.navKey).toBe('collaboration');
    expect(getRouteMeta('/workspace/collaboration')?.title).toBe('协作群');
    expect(getMergedRouteMetas()).toEqual(routeMetaList);
  });

  it('/workspace 不再占导航位（无 navKey）；子路由按最长前缀解析', () => {
    expect(getRouteMeta('/workspace')?.navKey).toBeUndefined();
    expect(getRouteMeta('/workspace/chat/session-1')?.navKey).toBe('conversation');
    expect(getRouteMeta('/workspace/collaboration/detail')?.navKey).toBe('collaboration');
  });

  it('实验室待办和任务使用独立路由元信息，并共同归属实验室导航', () => {
    expect(getRouteMeta('/lab/todos')).toEqual(
      expect.objectContaining({ path: '/lab/todos', title: '待办', navKey: 'lab' }),
    );
    expect(getRouteMeta('/lab/tasks')).toEqual(
      expect.objectContaining({ path: '/lab/tasks', title: '任务', navKey: 'lab' }),
    );
  });

  it('任务列表保留路由元信息，但不再占产品导航位', () => {
    expect(getRouteMeta('/work/my-task')).toEqual(
      expect.objectContaining({ path: '/work/my-task', title: '任务列表', section: 'legacy' }),
    );
    expect(getRouteMeta('/work/my-task')?.navKey).toBeUndefined();
    expect(getMergedNavigationItems().some((item) => item.id === 'my-task')).toBe(false);
  });

  it('Bot 编辑器为独立工作台，列表页仍保留全局导航', () => {
    expect(getRouteMeta('/bot-workshop/detail')?.navigationVisibility).toBe('hidden');
    expect(getRouteMeta('/bot-workshop')?.navigationVisibility).not.toBe('hidden');
  });
});

describe('getMergedNavigationItems（Open Core 默认 capabilities）', () => {
  // workspace-conversation-navigation-refactor：原「对话协作」项拆分为
  // 对话（/workspace/chat）与 协作群（/workspace/collaboration）两个一级入口。
  it('exposes separate conversation and collaboration navigation items', () => {
    expect(navigationItems.filter((item) => item.section === 'collab')).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ id: 'conversation', label: '对话', path: '/workspace/chat' }),
        expect.objectContaining({ id: 'collaboration', label: '协作群', path: '/workspace/collaboration' }),
      ]),
    );
  });

  it('双固定分组：flat 序 = collab → bot，组内基线项原序', () => {
    const merged = getMergedNavigationItems();
    expect(merged.filter((item) => item.section === 'collab').map((item) => item.id)).toEqual([
      'conversation',
      'collaboration',
      'collaboration-square',
      'lab',
    ]);
    expect(merged.filter((item) => item.section === 'bot').map((item) => item.id)).toEqual([
      'bot-workshop',
      'task-escort',
      'evolution-factory',
    ]);
    expect(merged.some((item) => item.id === 'my-task')).toBe(false);
  });

  it('同路由就地改名项归组正确（Bot 管理 / 发现）', () => {
    const merged = getMergedNavigationItems();
    const bot = merged.find((item) => item.id === 'bot-workshop');
    expect(bot?.label).toBe('Bot 管理');
    expect(bot?.section).toBe('bot');

    const found = merged.find((item) => item.id === 'collaboration-square');
    expect(found?.label).toBe('发现');
    expect(found?.section).toBe('collab');
  });

  it('无产品导航位的存量入口均不出现在侧栏', () => {
    expect(getMergedNavigationItems().some((item) => item.id === 'my-task')).toBe(false);
    expect(getMergedNavigationItems().some((item) => item.id === 'admin')).toBe(false);
    expect(getMergedNavigationItems().some((item) => item.id === 'collaboration-privacy')).toBe(false);
  });

  it('基线 navigationItems 数组字面量本身不被改动（分组与过滤只发生在合并点）', () => {
    expect(getMergedNavigationItems().map((item) => item.id)).toEqual(navigationItems.map((item) => item.id));
    expect(navigationItems.some((item) => item.id === 'admin')).toBe(false);
  });
});

describe('getMergedNavigationItems（internal overlay 注入语义）', () => {
  it('内部项按自身 section 追加到同名产品分组末尾', () => {
    extendCapabilities({
      getInternalNavigationItems: () => ({
        status: 'available',
        value: [
          {
            id: 'capability-workshop',
            label: '能力管理',
            path: '/capability-workshop',
            icon: Sparkles,
            section: 'bot',
            description: '管理 Skill 与 MCP',
          },
          {
            id: 'market',
            label: '能力市场',
            path: '/market',
            icon: Compass,
            section: 'bot',
            description: '发现和添加通用能力',
          },
        ],
      }),
      getShellVisibility: () => ({
        status: 'available',
        value: { spaceSwitcher: true, notificationBell: true, globalSearch: true },
      }),
    });

    const merged = getMergedNavigationItems();
    expect(merged.map((item) => item.id)).toEqual([
      'conversation',
      'collaboration',
      'collaboration-square',
      'lab',
      'bot-workshop',
      'capability-workshop',
      'market',
      'task-escort',
      'evolution-factory',
    ]);
    expect(merged.find((item) => item.id === 'capability-workshop')?.label).toBe('能力管理');
  });
});
