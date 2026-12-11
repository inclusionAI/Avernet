/** ConversationBotItemLayout —— Bot 行显隐与让位布局的纯计算（自 ConversationBotItem
 * 拆出：TC-G005 行数门禁）。2026-11-04 显隐重构：操作组仅 hover/键盘/菜单打开/触屏
 * 显示（触屏常显→让位同步常显），展开态不再整组钉住；激活标记（🔍 检索/实例、归属/
 * 范围筛选非默认项）常显并按数量预留静态让位。 */
import type { ConversationOrigin, ConversationSessionScope } from '@/domain/conversation/types';

export interface BotRowLayoutInputs {
  isManaged: boolean;
  /** 管理视角的只读分组（others：无新建会话等会话类操作；「Bot 管理」管理动作保留）。 */
  isOthers: boolean;
  canFavorite: boolean;
  origin: ConversationOrigin;
  scope: ConversationSessionScope;
  /** 已生效的会话检索条件（空串 = 未生效）。 */
  sessionKey: string;
  expanded: boolean;
  unavailable: boolean;
  hasSessionControls: boolean;
  /** Coding Bot 归档能力可用时，已归档范围也继续暴露 Bot 行的 sessionID 检索入口。 */
  supportsArchives: boolean;
  /** 实例范围聚合行标记（🔍 检索/实例命中时计入常显让位）。 */
  searchMarked: boolean;
  /** 新建会话请求在途：loading 图标常显并计入静态让位（caller Bot 首次会话要等容器部署，
   *  鼠标移开不丢进度反馈，同时消除让位渐隐窗口与徽标的重合）。 */
  createSessionPending: boolean;
  /** 「Bot 管理」菜单入口条件成立（回调存在且 bot.spaceId 有值）。 */
  hasManagement: boolean;
  /** 好友 Bot「移除好友」入口条件成立（好友分组 + 移除回调存在；不依赖 Bot 可用性）。 */
  canRemoveFriend: boolean;
}

export interface BotRowLayout {
  filterActive: boolean;
  searchActive: boolean;
  /** 搜索入口在 all 下保留；Coding Bot 已归档 scope 复用同一入口，不在归档列表内另建搜索框。 */
  searchVisible: boolean;
  showFilter: boolean;
  showMenu: boolean;
  /** 好友 Bot「移除好友」入口可见(移除不依赖 Bot 服务可用性,含不可用 Bot)。 */
  showRemoveFriend: boolean;
  /** 操作区渲染门控：可用行走既有会话入口；不可用 Bot 仅保留常驻「更多操作」（运维直达）。 */
  stripVisible: boolean;
  /** 操作组 hover 让位的三档右侧预留（86/112/138px）。 */
  hoverActionsPadding: string;
  /** 新建会话在途的静态让位（与操作组同宽）：loading 图标落位随条内图标组成浮动，需整宽预留。 */
  pendingCreatePadding: string;
  pinnedMarkCount: number;
  pinnedMarked: boolean;
  pinnedMarkPadding: string;
}

export function resolveBotRowLayout(inputs: BotRowLayoutInputs): BotRowLayout {
  const {
    isManaged,
    isOthers,
    canFavorite,
    origin,
    scope,
    sessionKey,
    expanded,
    unavailable,
    hasSessionControls,
    supportsArchives,
    searchMarked,
    createSessionPending,
    hasManagement,
    canRemoveFriend,
  } = inputs;
  // 筛选/搜索的激活与可见:归属 others 或非默认范围点亮筛选;归属+范围筛选对管理 Bot 开放,
  // 好友 Bot 仅在有收藏能力时暴露「会话」范围。Coding Bot 归档范围复用 Bot 行 sessionID
  // 检索，避免归档列表内再出现第二个搜索框。
  const filterActive = (isManaged && origin !== 'mine') || (canFavorite && scope === 'favorite') || scope === 'archived';
  const searchActive = sessionKey !== '';
  const searchVisible = scope === 'all' || (scope === 'archived' && supportsArchives);
  const showFilter = isManaged || canFavorite;
  // 「Bot 管理」是管理动作而非会话动作,不随只读视角隐藏(归属筛选切到他人发起后,
  // owner 仍应可从行直达管理页;新建会话等会话类入口维持只读隐藏)。
  const showMenu = hasManagement;
  const showRemoveFriend = canRemoveFriend && !isOthers;
  // 操作区渲染门控:可用行走既有会话入口;不可用 Bot 仅保留常驻可达入口(「Bot 管理」
  // 运维直达 / 好友行「移除好友」——移除只作用于好友关系维度,不依赖 Bot 服务可用性)。
  const stripVisible = (hasSessionControls && !unavailable) || (unavailable && showMenu) || showRemoveFriend;
  // 展开态的收起入口并入右侧操作组。发布分支已将渐隐区收紧 10px：
  // 3/4/5 个按钮分别预留 86/112/138px（按钮 24px + 间隙 2px）。
  const actionButtonCount =
    (expanded ? 1 : 0) +
    (!isOthers ? 1 : 0) +
    (searchVisible ? 1 : 0) +
    (showFilter ? 1 : 0) +
    (showMenu ? 1 : 0) +
    (showRemoveFriend ? 1 : 0);
  // hover 让位(2026-11-04 显隐重构):操作组仅 hover/键盘/菜单打开/触屏显示(触屏常显
  // → 让位同步常显),展开态不再整组钉住;激活 icon 让位见 pinnedMarkPadding。
  // 展开+菜单达 5 按钮时 hover 让位需 138px(原 pinned 独有档位下沉到 hover 变体)。
  const hoverActionsPadding =
    actionButtonCount >= 5
      ? 'group-hover:pr-[138px] group-focus-within:pr-[138px] group-has-[[data-state=open]]:pr-[138px] [@media(hover:none)]:pr-[138px]'
      : actionButtonCount >= 4
        ? 'group-hover:pr-[112px] group-focus-within:pr-[112px] group-has-[[data-state=open]]:pr-[112px] [@media(hover:none)]:pr-[112px]'
        : 'group-hover:pr-[86px] group-focus-within:pr-[86px] [@media(hover:none)]:pr-[86px]';
  // AF-01 重合修复（2026-12-11，Dima 2026120700121286865 验收发现）：loading 图标在右锚
  // 操作条内的实际落位随图标组成浮动，按标记数计的窄让位（pr-9~pr-[86px]）盖不住它——
  // 非 hover 态徽标常显 + loading 常显必然同屏。在途期间改用与操作组同宽的静态让位，
  // 行内容（名称+徽标）与整条操作区（含 loading 图标）互不重合，视觉与 hover 态一致。
  const pendingCreatePadding = createSessionPending
    ? actionButtonCount >= 5
      ? 'pr-[138px]'
      : actionButtonCount >= 4
        ? 'pr-[112px]'
        : 'pr-[86px]'
    : '';
  // 常显 icon 让位保留真正常驻的标记:激活条件(🔍 检索/实例、归属/范围筛选非默认项)与
  // 新建会话在途 loading(2026-12-07 重合修复:caller Bot 首次会话要等容器部署,等待期长,
  // 进度反馈常显并静态让位,消除与行尾徽标的重合)。
  // 2026-11-05 回归修正:展开态收起按钮是 hover 操作,不再计入静态让位;若仍常驻会让
  // Bot 行静默态保留一块右侧空位,并连带隐藏徽章。
  const pinnedMarkCount =
    (searchMarked && searchVisible ? 1 : 0) + (filterActive ? 1 : 0) + (createSessionPending ? 1 : 0);
  const pinnedMarked = !unavailable && pinnedMarkCount > 0;
  const pinnedMarkPadding = pinnedMarkCount >= 3 ? 'pr-[86px]' : pinnedMarkCount >= 2 ? 'pr-[60px]' : 'pr-9';
  return {
    filterActive,
    searchActive,
    searchVisible,
    showFilter,
    showMenu,
    showRemoveFriend,
    stripVisible,
    hoverActionsPadding,
    pendingCreatePadding,
    pinnedMarkCount,
    pinnedMarked,
    pinnedMarkPadding,
  };
}
