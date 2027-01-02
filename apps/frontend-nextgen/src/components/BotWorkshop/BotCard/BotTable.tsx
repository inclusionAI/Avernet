import { DataTable } from '@/components/ui/DataTable';
import { useBotTableColumns } from '@/hooks/useBotTableColumns';
import { useBotTableEngineVersions } from '@/hooks/useBotTableEngineVersions';
import React from 'react';
import { DesktopOfflineNotice, DesktopStartProgress } from './DesktopStartProgress';
import type { BotTableProps } from './botTableTypes';

export type { BotInventoryActions, BotTableProps } from './botTableTypes';

const BotTable: React.FC<BotTableProps> = ({
  bots,
  ariaLabel = 'Bot 列表',
  onView,
  onEdit,
  onConversation,
  canOpenConversation,
  onOpenLogs,
  onOpenTaskInstances,
  canOpenTaskInstances,
  onOpenContainers,
  canViewContainers,
  containerUserId,
  currentUserId,
  onEngineVersionUpdated,
  onChangeSpace,
  onAuthorize,
  onPublicationChanged,
  onPublicationGateBlocked,
  onViewPublishProgress,
  onOpenEvaluation,
  onOpenEvalHistory,
  onAction,
  onClaimLock,
  onReleaseLock,
  getInventoryActions,
  getLogAction,
  getCollaborationMode,
  getGeneralConfigAvailability,
  onGeneralConfig,
  getCopyAvailability,
  onCopy,
  onRetryCopy,
  pinnedBotIds,
  onTogglePin,
  pinPendingBotIds,
}) => {
  const showOwner = bots.some((bot) => bot.spaceKind === 'team');
  const [expandedProgressIds, setExpandedProgressIds] = React.useState<Set<string>>(() => new Set());
  const [openMenuKey, setOpenMenuKey] = React.useState<string>();
  const toggleProgress = React.useCallback((botId: string) => {
    setExpandedProgressIds((current) => {
      const next = new Set(current);
      if (next.has(botId)) next.delete(botId);
      else next.add(botId);
      return next;
    });
  }, []);
  const showDescriptionColumn = bots.some((bot) => (bot.description?.trim().length ?? 0) > 28);
  const engineVersions = useBotTableEngineVersions({
    bots,
    userId: containerUserId,
    onUpdated: onEngineVersionUpdated,
  });
  const columns = useBotTableColumns({
    showOwner,
    showDescriptionColumn,
    expandedProgressIds,
    toggleProgress,
    openMenuKey,
    setOpenMenuKey,
    engineVersionStates: engineVersions.states,
    engineVersionUpdateAvailability: engineVersions.updateAvailability,
    containerUserId,
    currentUserId,
    onView,
    onEdit,
    onConversation,
    canOpenConversation,
    onOpenLogs,
    onOpenTaskInstances,
    canOpenTaskInstances,
    onOpenContainers,
    canViewContainers,
    onChangeSpace,
    onAuthorize,
    onPublicationChanged,
    onPublicationGateBlocked,
    onViewPublishProgress,
    onOpenEvaluation,
    onOpenEvalHistory,
    onAction,
    onClaimLock,
    onReleaseLock,
    getInventoryActions,
    getLogAction,
    getCollaborationMode,
    getGeneralConfigAvailability,
    onGeneralConfig,
    getCopyAvailability,
    onCopy,
    onRetryCopy,
    pinnedBotIds,
    onTogglePin,
    pinPendingBotIds,
    onOpenEngineInfo: engineVersions.openInfo,
    onUpdateEngineVersion: engineVersions.openUpdate,
  });
  return (
    <>
      <DataTable
        columns={columns}
        rows={bots}
        getRowKey={(bot) => bot.cardId ?? bot.entityKey}
        rowHeight="h-18"
        renderExpandedRow={(bot) =>
          bot.deployment === 'local' &&
          ['deploying', 'failed', 'offline'].includes(bot.lifecycle) &&
          expandedProgressIds.has(bot.id) ? (
            bot.lifecycle === 'offline' ? (
              <DesktopOfflineNotice botId={bot.id} />
            ) : (
              <DesktopStartProgress botId={bot.id} />
            )
          ) : null
        }
        ariaLabel={ariaLabel}
        minWidth={showOwner ? 'min-w-[1168px]' : 'min-w-[1088px]'}
      />
      {engineVersions.dialogs}
    </>
  );
};

export default BotTable;
