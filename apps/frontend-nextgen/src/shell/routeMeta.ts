import { getCapabilities } from '@/capabilities';

/**
 * 路由分组（refactor-global-nav-shell）：collab=协作分组、bot=Bot 分组、legacy=无产品导航位的
 * 存量页面（只保留直接链接访问）、dev=开发页（不进侧栏分组导航）。原 work/manage 双区域模型随顶栏区域 Tab 退役。
 */
export type RouteSection = 'collab' | 'bot' | 'legacy' | 'dev';

export interface RouteMeta {
  path: string;
  title: string;
  section: RouteSection;
  /** 对应侧栏导航项 id；不占导航位的路由（如 /space-admin、/ticket-center）缺省。 */
  navKey?: string;
  openCore: boolean;
  /** 精简协作入口保留 boot 与权限，只隐藏全局导航。 */
  navigationVisibility?: 'hidden';
}

// Open Core 基线 route meta。内部专属路由已剥离，
// 由 internal overlay 经 capability `getInternalRouteMetas` 注入，避免内部业务
// 入口字面量进 Open Core 产物（open-core-export-plan §5.2 / §5.6
// 「导航中的内部入口」必须物理分隔）。
export const routeMetaList: RouteMeta[] = [
  // workspace-conversation-navigation-refactor：/workspace 拆分为两个一级入口；
  // 对话页以登录用户视角展示管理 Bot / 好友 Bot。
  {
    path: '/workspace/chat',
    title: '对话',
    section: 'collab',
    navKey: 'conversation',
    openCore: true,
  },
  {
    path: '/workspace/collaboration',
    title: '协作群',
    section: 'collab',
    navKey: 'collaboration',
    openCore: true,
  },
  {
    path: '/workspace/collaboration-only',
    title: '协作群',
    section: 'collab',
    openCore: true,
    navigationVisibility: 'hidden',
  },
  {
    path: '/workspace/collaboration/group',
    title: '协作群',
    section: 'collab',
    openCore: true,
    navigationVisibility: 'hidden',
  },
  {
    path: '/workspace/collaboration/session',
    title: '协作群',
    section: 'collab',
    openCore: true,
    navigationVisibility: 'hidden',
  },
  // /workspace 仅重定向到 /workspace/chat（重定向注册在 config/routes.ts，见 plan Task 8），
  // 不占导航位（无 navKey）；重定向落地前存量 /workspace 子路由（invite / bcn chat detail）
  // 仍按本条解析标题。
  {
    path: '/workspace',
    title: '对话协作',
    section: 'collab',
    openCore: true,
  },
  {
    path: '/work/my-task',
    title: '任务列表',
    section: 'legacy',
    openCore: true,
  },
  // 发现页自带模块级 SquareIdentityPicker。
  {
    path: '/collaboration-square',
    title: '发现',
    section: 'collab',
    navKey: 'collaboration-square',
    openCore: true,
  },
  {
    path: '/collaboration-square/experts',
    title: '专家',
    section: 'collab',
    navKey: 'collaboration-square',
    openCore: true,
  },
  {
    path: '/collaboration-square/bots',
    title: '发现 Bot',
    section: 'collab',
    navKey: 'collaboration-square',
    openCore: true,
  },
  {
    path: '/collaboration-square/groups',
    title: '发现群组',
    section: 'collab',
    navKey: 'collaboration-square',
    openCore: true,
  },
  {
    path: '/collaboration-square/tasks',
    title: '发现任务',
    section: 'collab',
    navKey: 'collaboration-square',
    openCore: true,
  },
  // 实验室一级导航：落地页 (/lab) 为功能卡网格，社区为实验室下首个内容 (/lab/community)。
  {
    path: '/lab',
    title: '实验室',
    section: 'collab',
    navKey: 'lab',
    openCore: true,
  },
  {
    path: '/lab/community',
    title: '社区',
    section: 'collab',
    navKey: 'lab',
    openCore: true,
  },
  {
    // 实验室「待办」工作台：当前空间待办、事件时序、互动和验收。
    path: '/lab/todos',
    title: '待办',
    section: 'collab',
    navKey: 'lab',
    openCore: true,
  },
  {
    // 实验室「任务」体验页:跨Bot跨群协同任务列表(状态类别筛选 + V2 详情副屏)。
    path: '/lab/tasks',
    title: '任务',
    section: 'collab',
    navKey: 'lab',
    openCore: true,
  },
  {
    path: '/evolution-factory/task-escort',
    title: '任务护航',
    section: 'bot',
    navKey: 'task-escort',
    openCore: true,
  },
  {
    path: '/evolution-factory',
    title: '智能进化',
    section: 'bot',
    navKey: 'evolution-factory',
    openCore: true,
  },
  {
    path: '/bot-workshop',
    title: 'Bot 管理',
    section: 'bot',
    navKey: 'bot-workshop',
    openCore: true,
  },
  // collab 形态一级页（Open 形态路由表不含该路径，meta 在 Open 下惰性无害）。
  {
    path: '/external-bots',
    title: '外部 Bot',
    section: 'bot',
    navKey: 'external-bots',
    openCore: true,
  },
  {
    path: '/bot-workshop/detail',
    title: 'Bot 详情',
    section: 'bot',
    navKey: 'bot-workshop',
    openCore: true,
    // 编辑器是独立工作台；全局主导航仅在返回 Bot 管理列表后恢复，避免与编辑器内的模块导航并列。
    navigationVisibility: 'hidden',
  },
  {
    path: '/bot-workshop/logs',
    title: 'Bot 日志',
    section: 'bot',
    navKey: 'bot-workshop',
    openCore: true,
  },
  {
    path: '/bot-workshop/task-instances',
    title: '定时任务',
    section: 'bot',
    navKey: 'bot-workshop',
    openCore: true,
  },
  { path: '/bot-workshop/scheduled-tasks', title: '定时任务', section: 'bot', navKey: 'bot-workshop', openCore: true },
  { path: '/bot-workshop/scheduled-tasks/detail', title: '定时任务详情', section: 'bot', navKey: 'bot-workshop', openCore: true },
  // split-admin-space-ticket-pages：管理后台单页拆分——两页面均不占导航位（故不设 navKey，
  // 侧栏不因路由高亮任何菜单项）；section 取 legacy 保持分段语义完备。原 /admin 系列 meta 随单页壳退役。
  {
    path: '/space-admin',
    title: '空间管理',
    section: 'legacy',
    openCore: true,
  },
  {
    path: '/ticket-center',
    title: '通知中心',
    section: 'legacy',
    openCore: true,
  },
  {
    path: '/components',
    title: '组件案例',
    section: 'dev',
    navKey: 'components',
    openCore: true,
  },
];

/**
 * 合并基线 routeMetaList 与内部 overlay 注入的内部 route meta。
 * 同步签名：capability 不发请求，直接返回当前形态可用的内部 meta 列表。
 * Open Core 形态下 capability 返回 `[]`，结果 = Open Core 基线；internal 形态下追加内部 7 条。
 */
export function getMergedRouteMetas(): RouteMeta[] {
  const internal = getCapabilities().getInternalRouteMetas();
  return internal.status === 'available' && internal.value.length
    ? [...routeMetaList, ...internal.value]
    : routeMetaList;
}

export function getRouteMeta(pathname: string) {
  return [...getMergedRouteMetas()]
    .sort((a, b) => b.path.length - a.path.length)
    .find((meta) => pathname === meta.path || pathname.startsWith(`${meta.path}/`));
}
