import { getCapabilities } from '@/capabilities';
import type { LucideIcon } from 'lucide-react';
import { Bot, Compass, FlaskConical, MessagesSquare, ShieldCheck, Users, Zap } from 'lucide-react';
import { getRouteMeta, type RouteSection } from './routeMeta';

/** 产品侧栏只展示协作与 Bot 两个固定分组。 */
export type NavigationSection = Extract<RouteSection, 'collab' | 'bot'>;

/** 产品侧栏分组展示名。 */
export const navSectionLabels: Record<NavigationSection, string> = {
  collab: '协作',
  bot: '管理',
};

export interface NavigationItem {
  id: string;
  label: string;
  path: string;
  icon: LucideIcon;
  section: NavigationSection;
  description: string;
  /** Optional overlay placement, after the baseline section ordering. */
  placement?: 'last';
}

// Open Core 基线一级导航项。内部专属入口已剥离（capability 注入），
// 由 internal overlay 经 capability `getInternalNavigationItems` 注入，
// 字面量与图标实例随内部 overlay（.internal-paths）物理剥离，不进 Open Core 产物
// （open-core-export-plan §5.2 / §5.6「导航中的内部入口」必须按开源模式分隔）。
//
// 归组映射（refactor-global-nav-shell design.md 决议表）：
// - 同路由就地改名归组 = 迁移即完成，不打 deprecated（bot-workshop→Bot管理、collaboration-square→发现）；
// - 无继任位存量项不展示在产品侧栏；存量页面仅保留直接 URL 访问能力；
// - 【管理后台】项已由 split-admin-space-ticket-pages 退役（拆分至 /space-admin、/ticket-center
//   独立路由，入口为空间切换弹层设置 icon / 通知弹层「查看全部」，不占导航位）。
// - workspace-conversation-navigation-refactor：原「对话协作」（/workspace）拆分为
//   对话（/workspace/chat）与 协作群（/workspace/collaboration）两个一级导航项；
//   /workspace 仅重定向到 /workspace/chat，不再占导航位。
export const navigationItems: NavigationItem[] = [
  {
    id: 'conversation',
    label: '对话',
    path: '/workspace/chat',
    icon: MessagesSquare,
    section: 'collab',
    description: '与 Bot 即时对话',
  },
  {
    id: 'collaboration',
    label: '协作群',
    path: '/workspace/collaboration',
    icon: Users,
    section: 'collab',
    description: '与用户和 Bot 即时协作',
  },
  {
    id: 'collaboration-square',
    label: '发现',
    path: '/collaboration-square',
    icon: Compass,
    section: 'collab',
    description: '发现专家模板、公开 Bot 与协作群',
  },
  {
    id: 'lab',
    label: '实验室',
    path: '/lab',
    icon: FlaskConical,
    section: 'collab',
    description: '实验性能力空间，承载社区、待办与任务',
  },
  {
    id: 'bot-workshop',
    label: 'Bot 管理',
    path: '/bot-workshop',
    icon: Bot,
    section: 'bot',
    description: '创建、配置和发布 Bot',
  },
  {
    id: 'task-escort',
    label: '任务护航',
    // 由页面根据可访问的工作流列表决定默认标签页。
    path: '/evolution-factory/task-escort',
    icon: ShieldCheck,
    section: 'bot',
    description: '观察任务运行并处置护航问题',
  },
  {
    id: 'evolution-factory',
    label: '智能进化',
    path: '/evolution-factory',
    icon: Zap,
    section: 'bot',
    description: '诊断、评估和优化 Bot',
  },
];

/**
 * 合并形态化导航基线（`getPrimaryNavigationItems`；Open Core/internal 默认 null → navigationItems）
 * 与 internal overlay 注入的额外导航项。
 * 合并策略：internal 项按自身 `section` 追加到同名分组末尾（internal overlay 的能力工坊/能力市场
 * 携带 `section: 'bot'`，落 Bot 分组），flat 序恒为 collab → bot。
 * 基线语义：显式空数组 [] 是**合法**覆盖（truthy，与 null 严格区分）=「空基线」——侧栏无基线项，
 * internal 注入项仍照常追加；null = 沿用模块基线数组（Open/internal 默认，行为零变化）；
 * status ≠ 'available' 与 null 同义，回退模块基线。
 *
 * split-admin-space-ticket-pages：【管理后台】基线项退役，getShellVisibility().adminEntry 形态
 * 过滤随之移除（getShellVisibility 剩 spaceSwitcher / notificationBell / globalSearch，全为形态级
 * 壳层入口；管理域形态开关归 getAdminSections）。
 * 见 openspec refactor-global-nav-shell / split-admin-space-ticket-pages。
 */
export function getMergedNavigationItems(): NavigationItem[] {
  // 形态化基线：capability 默认返回 null → 模块基线数组（Open/internal 现状）；
  // collab 装配覆盖为三项极简导航。显式 [] 为合法「空基线」覆盖（truthy，区别于 null），
  // internal 注入项仍按 section 追加；status 非 available 时与 null 同义（回退模块基线）。
  const primary = getCapabilities().getPrimaryNavigationItems();
  const baseline = primary.status === 'available' && primary.value ? primary.value : navigationItems;
  const internal = getCapabilities().getInternalNavigationItems();
  const grouped: Record<NavigationSection, NavigationItem[]> = {
    collab: baseline.filter((item) => item.section === 'collab'),
    bot: baseline.filter((item) => item.section === 'bot'),
  };
  if (internal.status === 'available' && internal.value.length) {
    // 未知 section 剔除（防御性收口：契约变更期的录入错误不进侧栏）。
    for (const item of internal.value) {
      if (grouped[item.section]) grouped[item.section].push(item);
    }
  }
  // Keep Task Escort immediately above Evolution after ordinary overlays, before explicit last items.
  for (const id of ['task-escort', 'evolution-factory']) {
    const index = grouped.bot.findIndex((item) => item.id === id);
    if (index >= 0) grouped.bot.push(...grouped.bot.splice(index, 1));
  }
  return [grouped.collab, grouped.bot].flatMap((items) => [
    ...items.filter((item) => item.placement !== 'last'),
    ...items.filter((item) => item.placement === 'last'),
  ]);
}

export function getNavigationItem(pathname: string) {
  const meta = getRouteMeta(pathname);
  const merged = getMergedNavigationItems();
  // 带 navKey 的路由按 meta 命中导航项；无导航位的路由（/space-admin、/ticket-center）
  // 侧栏不高亮任何菜单项，落 prefix 兜底匹配（同样不会命中）。
  if (meta?.navKey && (meta.section === 'collab' || meta.section === 'bot')) {
    return merged.find((item) => item.id === meta.navKey);
  }

  return [...merged]
    .sort((a, b) => b.path.length - a.path.length)
    .find((item) => pathname === item.path || pathname.startsWith(`${item.path}/`));
}
