import type { ConversationBotSection, ConversationSessionScope } from '@/domain/conversation/types';
import type { ConversationFavoritesModel } from './useConversationFavorites';
import type { ConversationSessionArchivesModel } from './useConversationSessionArchives';
import type { ConversationSessionActionsModel } from './useConversationSessionActions';
import type { ConversationSessionCleanupModel } from './useConversationSessionCleanup';

export interface ConversationSessionsModel {
  favorites: ConversationFavoritesModel;
  archives: ConversationSessionArchivesModel;
  actions: ConversationSessionActionsModel;
  /** 历史会话按名称批量清理：有界扫描预览 + 逐条删除。 */
  cleanup: ConversationSessionCleanupModel;
  openBotIds: Record<string, true>;
  toggleBot(botId: string, section: ConversationBotSection): void;
  /** section 缺省时按目录中该 Bot 的首个管理域视图(managed/team)解析；双关系 Bot 必须显式传。 */
  selectMineSession(botId: string, sessionId: string, section?: 'managed' | 'team'): void;
  selectFriendBotSession(botId: string, sessionId: string): void;
  retrySessions(botId: string, section: ConversationBotSection): void;
  /** section 缺省时沿用旧语义(首个管理域视图,好友独有时取 friend);双关系 Bot 必须显式传。 */
  createSession(botId: string, section?: ConversationBotSection): Promise<void>;
  /** Bot 级会话创建在途标记；用于行尾 + 与空态创建按钮共享同一 pending。 */
  isCreatingSession(botId: string): boolean;
  loadMoreSessions(botId: string, section: ConversationBotSection, scope: ConversationSessionScope): Promise<void>;
}
