import type { EngineVersionUpdateAvailability } from '@/domain/botEngineVersion';
import type { BotActionAvailability, BotDomain } from '@/domain/botWorkshop';
import type { BotEngineVersionState } from '@/hooks/useBotEngineVersions';
import type { Dispatch, SetStateAction } from 'react';
import type { BotCardManagementAction } from './config';

export type BotInventoryActions = Partial<Record<'view' | 'chat' | 'edit', BotActionAvailability>>;

export interface BotTableProps {
  bots: BotDomain[];
  ariaLabel?: string;
  onView: (bot: BotDomain) => void;
  onEdit?: (bot: BotDomain) => void;
  onConversation?: (bot: BotDomain) => void;
  canOpenConversation?: (bot: BotDomain) => boolean;
  onOpenLogs?: (bot: BotDomain) => void;
  onOpenTaskInstances?: (bot: BotDomain) => void;
  canOpenTaskInstances?: (bot: BotDomain) => boolean;
  onOpenContainers?: (bot: BotDomain) => void;
  canViewContainers?: (bot: BotDomain) => boolean;
  containerUserId?: string;
  /** 当前用户 OpenApi ID,copy 态重试/删除 owner 门控用(useBotWorkshop.currentUserId)。 */
  currentUserId?: string;
  onEngineVersionUpdated?: (bot: BotDomain) => Promise<void> | void;
  onChangeSpace?: (bot: BotDomain) => void;
  onAuthorize?: (bot: BotDomain) => void;
  onPublicationChanged?: () => Promise<void>;
  onPublicationGateBlocked?: (bot: BotDomain) => void;
  /** 打开只读分批发布进度 Modal(部署中/正式运行的 service bot)。传 publicationId 避免重复查列表。 */
  onViewPublishProgress?: (bot: BotDomain, publicationId: number, internalStatus?: string, version?: number) => void;
  onAction?: (action: BotCardManagementAction, bot: BotDomain) => Promise<void>;
  onClaimLock?: (bot: BotDomain) => Promise<void>;
  onReleaseLock?: (bot: BotDomain) => Promise<void>;
  getInventoryActions?: (bot: BotDomain) => BotInventoryActions | undefined;
  getLogAction?: (bot: BotDomain) => BotActionAvailability | undefined;
  getCollaborationMode?: (bot: BotDomain) => 'authorize' | 'request' | undefined;
  getGeneralConfigAvailability?: (bot: BotDomain) => { enabled: boolean; disabledReason?: string } | undefined;
  onGeneralConfig?: (bot: BotDomain) => void;
  onOpenEvaluation?: (bot: BotDomain) => void;
  onOpenEvalHistory?: (bot: BotDomain) => void;
  /** 复制 Bot 入口可用性;engine/编辑权限/状态前置规则在 canCopyBot 内收敛。 */
  getCopyAvailability?: (bot: BotDomain) => { visible: boolean; enabled: boolean; disabledReason?: string } | undefined;
  /** 触发复制 Modal。仅在 getCopyAvailability(bot).enabled 时回调。 */
  onCopy?: (bot: BotDomain) => void;
  /** 重试复制(dst bot);BotStatusCell 在 copy_state=FAILED 时浮现的重试入口。 */
  onRetryCopy?: (bot: BotDomain) => void;
  /** 当前空间已置顶的 Bot id;置顶行排到列表顶部并带标识。 */
  pinnedBotIds?: ReadonlySet<string>;
  /** 置顶/取消置顶开关(每个空间独立、每空间最多 5 个)。 */
  onTogglePin?: (bot: BotDomain) => void;
  /** 置顶在途。 */
  pinPendingBotIds?: ReadonlySet<string>;
}

export type BotTableColumnOptions = Pick<
  BotTableProps,
  | 'onView'
  | 'onEdit'
  | 'onConversation'
  | 'canOpenConversation'
  | 'onOpenLogs'
  | 'onOpenTaskInstances'
  | 'canOpenTaskInstances'
  | 'onOpenContainers'
  | 'canViewContainers'
  | 'containerUserId'
  | 'currentUserId'
  | 'onChangeSpace'
  | 'onAuthorize'
  | 'onPublicationChanged'
  | 'onPublicationGateBlocked'
  | 'onViewPublishProgress'
  | 'onAction'
  | 'onClaimLock'
  | 'onReleaseLock'
  | 'getInventoryActions'
  | 'getLogAction'
  | 'getCollaborationMode'
  | 'getGeneralConfigAvailability'
  | 'onGeneralConfig'
  | 'onOpenEvaluation'
  | 'onOpenEvalHistory'
  | 'getCopyAvailability'
  | 'onCopy'
  | 'onRetryCopy'
  | 'pinnedBotIds'
  | 'onTogglePin'
  | 'pinPendingBotIds'
> & {
  showOwner: boolean;
  showDescriptionColumn: boolean;
  expandedProgressIds: Set<string>;
  toggleProgress: (botId: string) => void;
  openMenuKey?: string;
  setOpenMenuKey: Dispatch<SetStateAction<string | undefined>>;
  engineVersionStates: Record<string, BotEngineVersionState | undefined>;
  engineVersionUpdateAvailability: Record<string, EngineVersionUpdateAvailability>;
  onOpenEngineInfo: (bot: BotDomain) => void;
  onUpdateEngineVersion: (bot: BotDomain) => void;
};
