export const routes = [
  // Open 形态默认入口 = 对外欢迎页(src/pages/Welcome)。internal overlay 声明 '/welcome' 覆盖项
  // (config/routes.internal.ts),内部形态经「/ → /welcome → /workspace」重定向链保持原默认入口,
  // 欢迎页组件不可达;本仓库本地 dev 恒为 internal 形态,页面不可见;Open 形态经 OSS 导出构建验收。
  // ⚠️ 本条 ext 不可被 internal 覆盖项取代:AppLayout 父节点同为 path='/',internal 若声明 '/'
  // 会被 filterConflicts 连布局带子路由整棵剥离(见 routes.internal.ts 注释)。
  { path: '/', redirect: '/welcome' },
  { path: '/work', redirect: '/workspace' },
  { path: '/manage', redirect: '/bot-workshop' },
  { path: '/bot-studio', redirect: '/bot-workshop' },
  // /capability-studio → /capability-workshop、/capability-market → /market 的旧深链
  // 别名随 Market / CapabilityWorkshop 路由一同下沉到 routes.internal.ts：
  // Open Core 无这些内部路由，保留此处重定向会让深链跳到不存在的目标而 404。
  {
    path: '/',
    component: '@/layouts/AppLayout',
    routes: [
      // workspace-conversation-navigation-refactor Task 8:
      // /workspace 拆为对话(/workspace/chat)与协作群(/workspace/collaboration)两页,
      // 旧混合 /workspace 页(Task 10 退休)经 redirect 只保深链不达;
      // 跨模块切换收口到 App Shell 一级导航。
      { path: '/workspace', redirect: '/workspace/chat' },
      { path: '/workspace/chat', component: '@/pages/Workspace/Chat' },
      { path: '/workspace/collaboration', component: '@/pages/Workspace/Collaboration' },
      { path: '/workspace/collaboration-only', component: '@/pages/Workspace/Collaboration/Focused' },
      { path: '/workspace/collaboration/group', component: '@/pages/Workspace/Collaboration/Focused' },
      { path: '/workspace/collaboration/session', component: '@/pages/Workspace/Collaboration/Focused' },
      { path: '/work/my-task', component: '@/pages/MyTask' },
      // Agent Compute：面向 agentswarm 网关的计算任务配置与运行观察页。
      // PRD v1.7 §1：主页面是运行列表；配置与详情各自独立成路由。
      { path: '/agent-compute', component: '@/pages/AgentCompute/List' },
      { path: '/agent-compute/new', component: '@/pages/AgentCompute/New' },
      { path: '/agent-compute/definitions', component: '@/pages/AgentCompute/Definitions' },
      { path: '/agent-compute/:runId', component: '@/pages/AgentCompute/Run' },
      // PRD v1.7 的规划路径（实验室 →「计算任务」）。同一套页面先挂在此别名下，
      // 让规格里的深链直接落到列表/配置/详情。
      { path: '/laboratory', redirect: '/lab' },
      { path: '/laboratory/agent-compute', component: '@/pages/AgentCompute/List' },
      { path: '/laboratory/agent-compute/new', component: '@/pages/AgentCompute/New' },
      { path: '/laboratory/agent-compute/definitions', component: '@/pages/AgentCompute/Definitions' },
      { path: '/laboratory/agent-compute/:runId', component: '@/pages/AgentCompute/Run' },
      { path: '/workspace/invite/:type/:token', component: '@/pages/Workspace/InviteAcceptPanel' },
      // BCN 协作会话外链落地页：判定参与方式后 replace 至 /workspace 协作群深链。
      { path: '/workspace/bcn/chat/detail', component: '@/pages/Workspace/BcnChatDetail' },
      // 老版分享链接路径兜底（/private-chat/chat?id=bot_id:owner_id）：老域名重定向在
      // 运维层完成域名/路径转换；组件运行时把 query 原样透传至 /workspace/chat，
      // 交由对话页解析链路（route.ts id 别名 + Guard）接管。
      { path: '/private-chat/chat', component: '@/pages/LegacyPrivateChatRedirect' },
      { path: '/collaboration-square', redirect: '/collaboration-square/bots' },
      { path: '/collaboration-square/experts', component: '@/pages/CollaborationSquare/Experts' },
      { path: '/collaboration-square/bots', component: '@/pages/CollaborationSquare/Bots' },
      { path: '/collaboration-square/groups', component: '@/pages/CollaborationSquare/Groups' },
      // 社区已从「发现」迁移到独立的「实验室」一级导航（/lab）：旧深链保留重定向，不 404。
      { path: '/collaboration-square/community', redirect: '/lab/community' },
      { path: '/collaboration-square/tasks', redirect: '/lab/community' },
      // 实验室落地页 = 功能卡网格（社区/待办/任务…），点对应卡片进入能力页。
      { path: '/lab', component: '@/pages/Lab' },
      { path: '/lab/community', component: '@/pages/Lab/Community' },
      { path: '/lab/todos/:todoId', component: '@/pages/Lab/Todos/TodoDetailPage' },
      { path: '/lab/todos', component: '@/pages/Lab/Todos' },
      { path: '/lab/tasks', component: '@/pages/Lab/Tasks' },
      { path: '/rsi', component: '@/pages/RsiWorkbench' },
      { path: '/evolution-factory', component: '@/pages/EvolutionFactory' },
      { path: '/evolution-factory/task-escort', component: '@/pages/TaskEscort' },
      { path: '/evolution-factory/new', component: '@/pages/EvolutionFactory/CreateTask' },
      { path: '/evolution-factory/tasks/:taskId', component: '@/pages/EvolutionFactory/TaskDetail' },
      { path: '/evolution-factory/domains/:ownerUserId/:domainId', component: '@/pages/EvolutionFactory/DomainDetail' },
      { path: '/evolution-factory/bench/runs/:benchRunId', component: '@/pages/EvolutionFactory/BenchRunDetail' },
      { path: '/bot-workshop', component: '@/pages/BotWorkshop' },
      { path: '/bot-workshop/logs', component: '@/pages/BotWorkshop/Logs' },
      { path: '/bot-workshop/task-instances', component: '@/pages/BotWorkshop/TaskInstances' },
      { path: '/bot-workshop/scheduled-tasks', component: '@/pages/BotWorkshop/ScheduledTasks' },
      { path: '/bot-workshop/scheduled-tasks/detail', component: '@/pages/BotWorkshop/ScheduledTasks' },
      { path: '/bot-workshop/detail', component: '@/pages/BotWorkshop/Detail' },
      // 兼容旧深链：健康检查功能下线后重定向回 Bot 管理列表，旧书签不 404。
      { path: '/bot-workshop/health-check', redirect: '/bot-workshop' },
      { path: '/bot-workshop/evaluation/:botId/versions/:botVersion', component: '@/pages/BotWorkshop/Evaluation' },
      // split-admin-space-ticket-pages：管理后台单页拆分，空间管理/通知中心为独立路由，均不占导航位
      //（入口 = 空间切换弹层设置 icon / 通知弹层「查看全部」）。
      { path: '/space-admin', component: '@/pages/SpaceAdmin' },
      { path: '/ticket-center', component: '@/pages/TicketCenter' },
      // 兼容旧深链：原 /admin 单页（#/admin + ?tab=）拆分后重定向至对应新路由，旧书签不 404。
      { path: '/admin', redirect: '/space-admin' },
      { path: '/admin/spaces', redirect: '/space-admin' },
      { path: '/admin/work-orders', redirect: '/ticket-center' },
      { path: '/components', component: '@/pages/ComponentExamples' },
      // 副屏引擎能力自测页（独立 ChatLayout，零对话依赖；对齐 /components 开发页约定）
      // 404 兜底：匹配 AppLayout 下未注册的子路由（如 /xyz），避免空白页。
      // 通配符 * 优先级最低，不会覆盖已注册精确路由；内源 overlay 注入的路由
      // 会追加到本数组末尾，仍按精确匹配优先命中，不受 * 位置影响。
      { path: '*', component: '@/pages/NotFound' },
    ],
  },
  {
    name: '设计规范',
    path: '/design-system',
    component: './Demo/DesignSystem',
  },
  // 独立聊天演示：不挂 AppLayout，与真实任务护航工作台和其数据源隔离。
  { path: '/demo/task-escort', component: '@/pages/Demo/TaskEscort' },
  // Open 形态对外欢迎页:顶层独立路由(同 /design-system 范式,AppLayout 外,不进工作台 Shell/侧栏)。
  // internal overlay 声明 '/welcome' 覆盖项物理取消本条 + stale 深链兜底(见 routes.internal.ts)。
  { path: '/welcome', component: '@/pages/Welcome' },
];
