// 管理 Bot / 好友 Bot 通用行:展开区 + 行内动作(归属筛选 / 新建会话)。
// 展开区按 section/origin 分流:managed+mine/friend 交互式 Session 列表(选中/新建/加载更多);
// managed+others 好友用户分组只读视图(分组渲染在 ConversationFriendGroup)。
import { usesLocalCodingSessionSearch } from '@/domain/conversation/codingSessionSearch';
import { Button } from '@/components/ui';
import { supportsBotSessionFavorites } from '@/domain/botEngine';
import { formatCodingOtherSessionTitle } from '@/domain/conversation/codingSessionOwnership';
import { isManagedConversationSection } from '@/domain/conversation/types';
import { cn } from '@/utils/cn';
import { AlertTriangle, Archive, ChevronRight, Loader2, Pin } from 'lucide-react';
import React from 'react';
import { AvatarTile } from '../../components/AvatarTile';
import { isCallerRuntimeBlocked } from '../hooks/useCallerConversationRuntime';
import { useConversationInstanceRow } from '../hooks/useConversationInstanceScope';
import type { ConversationBotItemProps } from './ConversationBotItem.types';
import { ConversationBotItemActions } from './ConversationBotItemActions';
import { resolveBotRowLayout } from './ConversationBotItemLayout';
import { OthersArea } from './ConversationBotOthersArea';
import { ConversationBotRuntimeBadge } from './ConversationBotRuntimeBadge';
import { ConversationBotUnavailableTooltip, resolveBotUnavailable } from './ConversationBotUnavailableTooltip';
import { ConversationSessionIdSearchInput } from './ConversationSessionIdSearchInput';

import { archiveShortcutCount } from './ConversationSessionArchivePresentation';
import { ConversationSessionArchives } from './ConversationSessionArchives';
import { ConversationSessionList } from './ConversationSessionList';

export const ConversationBotItem = React.memo(function ConversationBotItem({
  bot,
  section,
  expanded,
  selectedSessionId,
  botSelected = false,
  expandedElsewhere = false,
  origin,
  scope,
  sessionKey,
  sessions,
  others,
  sessionArchives,
  archiveCount,
  sessionArchiveActions,
  flatCodingSharedSessions = false,
  onToggle,
  onOriginChange,
  onScopeChange,
  onSearchSession,
  onCreateSession,
  onSelectSession,
  onLoadMore,
  onToggleFavorite,
  isFavoritePending,
  onOpenBotManagement,
  onRemoveFriend,
  replyingSessionId,
  createSessionPending = false,
  callerRuntimeState,
  sessionActions,
  pinned = false,
  pinPending = false,
  onTogglePin,
}: ConversationBotItemProps) {
  const isManaged = isManagedConversationSection(section);
  const isOthers = isManaged && origin === 'others';
  // AgentCoding-only list exceptions. Ordinary bots keep the generic others read-only row.
  const isAgentCoding = bot.isAgentCodingBot === true;
  const allowCodingSharedOriginActions = isAgentCoding;
  const allowCodingActionsWithInitiator = isOthers && allowCodingSharedOriginActions;
  const isArchiveScope = isManaged && scope === 'archived';
  const supportsCollab = Boolean(sessionArchives && sessionArchiveActions);
  const count = isArchiveScope && sessionArchives ? archiveShortcutCount(sessionArchives, origin) : archiveCount;
  const supportsArchives = isManaged && isAgentCoding && count !== undefined;
  const hasSessionControls = bot.chatable;
  const interactive = bot.chatable;
  // Bot 状态异常或好友服务 Bot 无 online 发布时，整行禁用并悬停提示原因。
  const { reason: unavailableReason, unavailable } = resolveBotUnavailable(bot, section);
  const callerBlocked = !unavailable && !isOthers && isCallerRuntimeBlocked(callerRuntimeState);
  const SessionArea = callerBlocked ? 'fieldset' : 'div';
  const canFavorite = supportsBotSessionFavorites(bot.engine);
  const [searchInputOpen, setSearchInputOpen] = React.useState(false);
  const localSearchKey = usesLocalCodingSessionSearch({ bot, section }, scope) ? sessionKey.trim() : '';
  const visibleSessions = React.useMemo(() => {
    const loaded = localSearchKey && sessions
      ? { ...sessions, items: sessions.items.filter((session) => session.sessionId.includes(localSearchKey)) }
      : sessions;
    if (isOthers || !flatCodingSharedSessions || !bot.isAgentCodingBot || !loaded) return loaded;
    return {
      ...loaded,
      items: loaded.items.map((session) => ({
        ...session,
        title: formatCodingOtherSessionTitle(session.sessionId, session.title),
      })),
    };
  }, [isOthers, flatCodingSharedSessions, bot.isAgentCodingBot, sessions, localSearchKey]);
  // 多实例服务 Bot 实例范围聚合视图(能力缺省 null → 零渲染零激活):实例行判定/检索输入禁用/圆点口径。
  const {
    scope: instanceScope,
    row: instanceRow,
    inputDisabled: instanceInputDisabled,
    marked: searchMarked,
  } = useConversationInstanceRow(bot, sessionKey !== '');
  // 显隐与让位布局（2026-11-04 重构）拆至 ConversationBotItemLayout（TC-G005）：hover 三档让位+激活标记常显。
  // 操作组常驻（2026-12-21，产品反转 #3614 展开态不钉住）：选中行 + 展开行钉住——
  // 「点开即操作」：用户点开的 Bot 行常显操作组，过滤/检索/跳转入口不依赖 hover 即可发现
  // （实测取证：hover 离开行即收起被误读为"选中丢失"）。单钉互斥（产品拍板）：存在其他
  // 展开行时选中行让位（展开行优先，避免选中行与展开行双钉并存）；收起展开行后选中行
  // 自动回钉。不可用行不参与（走既有「Bot 管理」常驻链路），未展开未选中的行维持
  // hover 显隐不变。
  const actionsPinned = (botSelected || expanded) && !expandedElsewhere && !unavailable;
  const {
    filterActive,
    searchActive,
    searchVisible,
    showFilter,
    showMenu,
    showRemoveFriend,
    stripVisible,
    hoverActionsPadding,
    pinnedActionsPadding,
    pinnedMarked,
    pinnedMarkPadding,
  } = resolveBotRowLayout({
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
    hasManagement: Boolean(onOpenBotManagement),
    canRemoveFriend: !isManaged && Boolean(onRemoveFriend),
    hasPin: Boolean(onTogglePin),
  });
  const showArchiveEntry = supportsArchives && scope === 'all';
  const suggestArchive = showArchiveEntry && Boolean(count) && count !== '0';
  const searchInputVisible = expanded && searchVisible && (searchInputOpen || searchActive);
  const handleSearchToggle = () => {
    if (!expanded) onToggle();
    setSearchInputOpen((current) => !current);
  };
  const handleToggle = () => {
    if (unavailable) return;
    if (!bot.chatable) return;
    onToggle();
  };
  /* 一级行与协作群统一为 40px：固定头像槽位，引擎徽章与名称同行跟随(2026-10-20 设计稿还原)。 */
  const row = (
    <div
      aria-disabled={unavailable || undefined}
      className={cn(
        'group relative mx-2 flex min-h-10 items-center gap-2 rounded-md px-2 transition-colors',
        'hover:bg-muted/60',
        unavailable && 'opacity-60',
      )}
    >
      <Button
        variant="ghost"
        aria-label={bot.displayName}
        aria-expanded={interactive && !unavailable ? expanded : false}
        onClick={handleToggle}
        className={cn(
          'flex h-auto min-h-10 min-w-0 flex-1 items-center justify-start gap-2 rounded-none px-0 py-0.5 text-left hover:bg-transparent',
          (!interactive || unavailable) && 'cursor-not-allowed',
          // 灰度统一(2026-12-21):unavailable 行只走行级 opacity-60 单档,不再叠加按钮级 opacity-50。
          !interactive && !unavailable && 'opacity-50',
        )}
      >
        {/* 头像 24px(2026-10-26 回退 #2990 紧凑单行形态):槽位保持 36px 不动 →
              会话行 ml-[52px]+pl-2 的 60px 标题起点几何契约不受影响。 */}
        <span className="relative flex h-9 w-9 shrink-0 items-center justify-center">
          <AvatarTile
            src={bot.avatarUrl}
            label={bot.displayName}
            className="h-6 w-6 rounded-full"
            fallbackContent={
              <span className="text-[10px] font-semibold leading-none tracking-[0.06em]">
                {bot.displayName.slice(0, 1)}
              </span>
            }
          />
          {/* 在线信号点已移除(随上游 #2990 收起竖轨同款裁决):metadata status 对
                已删除 Bot 仍残留 ACTIVE,绿点失真误导;待后端好友关系/元数据同步修复后再恢复。 */}
        </span>
        <div
          className={cn(
            // 名称/tag 以扣除操作区让位后的内容盒为响应基准；沿用发布分支的紧凑 gap-1。
            'flex min-w-0 flex-1 items-center gap-1 @container/conversation-bot-title',
            // 发布分支已把渐隐区由 20px 收紧到 10px。收起按钮并入操作组后，
            // 4/5 个按钮分别预留 112/138px；收起态 3/4 个按钮分别为 86/112px。
            stripVisible && !callerBlocked
              ? unavailable
                ? 'pr-9'
                : actionsPinned
                ? // 选中行常驻让位(2026-12-21):操作组常显,静态 pr 与 hover 三档同宽;
                  // 常显指示器让位被整组让位包含,不再单独叠加。
                  pinnedActionsPadding
                : pinnedMarked
                ? // 常显指示器静态让位 + hover 全组让位叠加(hover 类特异性高,非 hover
                  // 态落在常显宽度;漏叠会让展开态 hover 出现的整组按钮压名称——同日修正)。
                  [pinnedMarkPadding, hoverActionsPadding]
                : hoverActionsPadding
              : false,
          )}
        >
          <span
            className={cn(
              // 名称是主信息，保留最小可视宽；tag 使用剩余空间并优先收缩。
              'min-w-12 truncate text-[13px] font-normal leading-[18px] tracking-[-0.08px] text-content-strong',
              // 发布分支选中态回归中性深色，与会话选中胶囊保持一致。
              botSelected && !unavailable && 'text-foreground',
            )}
          >
            {bot.displayName}
          </span>
          {pinned && (
            <span
              className="inline-flex shrink-0 items-center gap-0.5 rounded bg-warning/10 px-1 text-[10px] font-medium leading-4 text-warning"
              aria-label="已置顶"
            >
              <Pin className="h-2.5 w-2.5" />
              置顶
            </span>
          )}
          {/* 操作区出现时沿用发布分支的名称优先策略；静默态仍按自然宽度展示长 tag。 */}
          <ConversationBotRuntimeBadge
            bot={bot}
            className={cn(
              stripVisible && !callerBlocked &&
                'group-hover:hidden group-focus-within:hidden group-has-[[data-state=open]]:hidden [@media(hover:none)]:hidden',
              // 仅不可用「更多」常驻时 badge 恒让位。展开态收起按钮现在只在 hover/键盘/
              // 触屏/菜单打开时出现,由下方 group 变体按需让位,静默态不再为保留空间隐藏 badge。
              stripVisible && unavailable && 'hidden',
              // 选中/展开行操作组常驻(2026-12-21):badge 恒让位给常驻操作组(拍板:让位隐藏,
              // 与不可用行同款;#3614 曾以此为由移除钉住,本次由选中+展开(至多两行)承担该代价)。
              stripVisible && !callerBlocked && actionsPinned && 'hidden',
            )}
          />
        </div>
        {!unavailable && callerRuntimeState === 'abnormal' && (
          <AlertTriangle className={cn('h-4 w-4 shrink-0 text-warning', callerBlocked && (showMenu || showRemoveFriend) && 'mr-7')} aria-label="该 Bot 的对话服务异常，重启后可恢复">
            <title>该 Bot 的对话服务异常，重启后可恢复</title>
          </AlertTriangle>
        )}
        {!unavailable && (callerRuntimeState === 'creating' || callerRuntimeState === 'preparing' || callerRuntimeState === 'restarting') && (
          <Loader2 className={cn('h-4 w-4 shrink-0 animate-spin text-primary', callerBlocked && (showMenu || showRemoveFriend) && 'mr-7')} aria-label="正在准备或恢复专属对话服务">
            <title>{callerRuntimeState === 'restarting' ? '对话服务重启中' : callerRuntimeState === 'preparing' ? '正在为你准备专属对话服务，完成后即可开始对话' : '正在创建会话'}</title>
          </Loader2>
        )}
      </Button>
      {stripVisible && (!callerBlocked || showMenu || showRemoveFriend) && (
        <ConversationBotItemActions
          bot={bot}
          expanded={expanded}
          isOthers={isOthers}
          unavailable={unavailable || callerBlocked}
          pinned={actionsPinned}
          filterActive={filterActive}
          searchVisible={searchVisible}
          searchMarked={searchMarked}
          showFilter={showFilter}
          supportsOrigin={isManaged}
          supportsFavorites={canFavorite}
          supportsArchives={supportsArchives}
          supportsCollab={supportsCollab}
          origin={origin}
          scope={scope}
          onOriginChange={onOriginChange}
          onScopeChange={onScopeChange}
          onCollapse={handleToggle}
          onCreateSession={onCreateSession}
          createSessionPending={createSessionPending}
          onSearchToggle={handleSearchToggle}
          showMenu={showMenu}
          onOpenBotManagement={onOpenBotManagement}
          showRemoveFriend={showRemoveFriend}
          onRemoveFriend={onRemoveFriend}
          pinActive={pinned}
          pinPending={pinPending}
          onTogglePin={onTogglePin}
        />
      )}
    </div>
  );
  return (
    <div>
      {/* 不可用 Bot 整行悬停提示原因(可用时包装器原样透传,不挂 Tooltip)。 */}
      <ConversationBotUnavailableTooltip reason={unavailableReason}>{row}</ConversationBotUnavailableTooltip>
      {expanded && hasSessionControls && !unavailable && (
        // 展开区不再整体缩进:session 行(dmore 平齐化 1:1)自带全宽行槽,交互热区在行内部分级。
        // 首帧 2px 下落淡入(2026-10-22 体验精修二轮):展开是「自 Bot 行生长出来」,
        // 而非瞬现的独立列表;reduced-motion 由 global.css 静止。
        <SessionArea disabled={callerBlocked || undefined} aria-disabled={callerBlocked || undefined} aria-label={`会话列表：${bot.displayName}`} className={cn('conversation-area-in min-w-0', callerBlocked && 'pointer-events-none opacity-50')}>
          {(callerRuntimeState === 'preparing' || callerRuntimeState === 'creating') && !isOthers && (
            <div className="ml-12 flex items-center gap-2 px-2 py-2 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" /> 新会话 · {callerRuntimeState === 'preparing' ? '准备中' : '创建中'}
            </div>
          )}
          {searchInputVisible && (
            <>
              {instanceRow && <instanceRow.capability.InstancePicker botId={bot.botId} />}
              <ConversationSessionIdSearchInput
                value={sessionKey}
                onSearch={onSearchSession}
                disabled={instanceInputDisabled}
                preserveDraftOnExternalClear={Boolean(instanceScope?.state.multiInstance)}
              />
            </>
          )}
          {isArchiveScope && isAgentCoding && (
            <div className="flex h-9 items-center justify-between pr-4 pl-[60px] text-[13px] text-content-strong">
              <span>已归档会话{count && ` ${count}`}</span>
              <Button
                variant="ghost"
                size="sm"
                aria-label="返回全部会话"
                onClick={() => onScopeChange('all')}
                className="h-7 px-2 text-primary"
              >
                返回全部
              </Button>
            </div>
          )}
          {isOthers && !flatCodingSharedSessions ? (
            <OthersArea others={others} />
          ) : isArchiveScope && sessionArchives && sessionArchiveActions ? (
            <ConversationSessionArchives
              origin={origin}
              state={sessionArchives}
              searchKeyword={sessionKey}
              readOnly={isOthers}
              onLoadMore={sessionArchiveActions.onLoadMore}
              onRetry={sessionArchiveActions.onRetry}
              onRestore={sessionArchiveActions.onRestore}
              onOpenRestored={(sessionId) => {
                onScopeChange('all');
                onSelectSession(sessionId);
              }}
              onPreview={sessionArchiveActions.onPreview}
            />
          ) : (
            <ConversationSessionList
              actions={isOthers && !allowCodingSharedOriginActions ? undefined : sessionActions}
              sessions={visibleSessions}
              selectedSessionId={selectedSessionId}
              onSelectSession={onSelectSession}
              onLoadMore={onLoadMore}
              onToggleFavorite={canFavorite && (!isOthers || allowCodingSharedOriginActions) ? onToggleFavorite : undefined}
              isFavoritePending={isFavoritePending}
              replyingSessionId={replyingSessionId ?? null}
              emptyTitle={
                localSearchKey ? '未在已加载会话中找到匹配的 SessionKey'
                  : suggestArchive ? '找不到之前的会话？试试下方「已归档」'
                  : isOthers ? '暂无他人发起的会话' : undefined
              }
              emptyMoreTitle={localSearchKey ? '未在已加载会话中找到匹配的 SessionKey' : undefined}
              showCreateHint={!isOthers && !localSearchKey && !suggestArchive}
              showInitiator={isOthers}
              allowActionsWithInitiator={allowCodingActionsWithInitiator}
              showFullTitleTooltip={isAgentCoding}
            />
          )}
          {showArchiveEntry && (
            <div className={cn(
              'sticky bottom-0 z-10 bg-[var(--conversation-list-bg)] px-2 pt-px',
              'before:absolute before:left-[60px] before:right-6 before:top-0 before:border-t before:border-divider/60',
            )}>
              <Button
                variant="ghost"
                aria-label="查看已归档会话"
                onClick={() => onScopeChange('archived')}
                className={cn(
                  'h-8 w-full justify-start gap-1.5 rounded-md pr-2 pl-8 text-[13px] font-normal',
                  'text-content-strong hover:bg-muted/60 hover:text-primary',
                )}
              >
                <Archive aria-hidden className="size-3.5" />
                已归档
                <span className="ml-auto text-xs tabular-nums">{count}</span>
                <ChevronRight aria-hidden className="size-3.5" />
              </Button>
            </div>
          )}
        </SessionArea>
      )}
    </div>
  );
});
