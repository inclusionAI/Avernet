import type { ConversationBotSection } from '@/domain/conversation';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import type { ChatMessage, PanelHandle } from '@tc-chat/core';
import type { UseSessionHistorySearchModel } from './sessionHistorySearchModel';

export type ChatHeaderPanelKind = 'detail' | 'history' | 'escort';

export interface ChatHeaderFavoritesModel {
  favorite: boolean;
  disabled: boolean;
  onToggle: () => void;
}

export interface UseChatHeaderPanelsOptions {
  session: BotChatSessionView | null;
  bot?: ChatBotView | null;
  userId: string | null;
  messages: ChatMessage[];
  /** 副屏 handle（与 ChatPanel panelRef 同源）。 */
  panelRef: React.RefObject<PanelHandle | null>;
  /** 当前选中会话的目录 section + botId（收藏切换需要）。 */
  section: ConversationBotSection;
  botId: string | null;
  /** 收藏模型（页面既有 useConversationSessions.favorites）。 */
  toggleFavorite: (botId: string, section: ConversationBotSection, sessionId: string) => Promise<boolean>;
  favoritePending: (botId: string, section: ConversationBotSection, sessionId: string) => boolean;
  openFileDrawer: () => void;
  closeFileDrawer: () => void;
  fileDrawerOpen: boolean;
  /** 是否启用任务副屏及其进入会话自动恢复逻辑。 */
  sidePaneEnabled?: boolean;
  /** 普通单聊先完成历史读取，再恢复任务副屏，避免首屏并发全量任务查询。 */
  historyReady?: boolean;
  /** Guard before leaving the embedded editor; Bot/session resets deliberately bypass it. */
  beforeEscortClose?: (proceed: () => void) => void;
}

export interface UseChatHeaderPanelsResult {
  /** 当前互斥开合中的面板；资源面板开合用 fileDrawerOpen 表达。 */
  openPanel: ChatHeaderPanelKind | null;
  togglePanel: (kind: ChatHeaderPanelKind) => void;
  /** Ensure the requested panel is open; repeated card clicks never toggle it closed. */
  showPanel: (kind: ChatHeaderPanelKind) => void;
  closePanel: () => void;
  runAfterEscortClose: (proceed: () => void) => void;
  /** 右缘域面板（资源抽屉含）即将展开前的副屏让位：收起副屏并记录回开标记，面板全收后自动回开。 */
  dismissSidePaneForPanels: () => void;
  /** 关闭右缘面板与文件副屏（切换会话等场景复位）。 */
  resetAll: () => void;
  favorites: ChatHeaderFavoritesModel;
  /** 副屏真实开合态（ChatLayoutPanelSlot onIsOpenChange 同步；toggle 乐观翻转其后纠偏）。 */
  sidePaneOpen: boolean;
  /** 会话无副屏内容（消息无 <AixUI type="panel">）时 Monitor 图标禁用，toggle 空转。 */
  sidePaneDisabled: boolean;
  toggleSidePane: () => void;
  /** 真实开合同步入口（接线至 ChatLayoutPanelSlot onOpenStateChange）。 */
  onSidePaneIsOpenChange: (open: boolean) => void;
  historySearch: UseSessionHistorySearchModel;
  /** 点击搜索结果后待定位高亮的 messageId（3s 后自动清除）。 */
  highlightMessageId: string | null;
  locateMessage: (messageId: string) => void;
}
