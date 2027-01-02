import { ExpertCreationDetails } from '@/components/BotWorkshop/ExpertCreationDetails';
import { BotEditLockAction } from '@/components/BotWorkshop/BotCard/BotEditLockAction';
import { usePersonalBotEditLock } from '@/hooks/usePersonalBotEditLock';
import { useBotEditorAddress } from './useBotEditorAddress';
import { useBotEditorPanels } from './useBotEditorPanels';
import { DetailDebugChat } from './DetailDebugChat';
import { DetailSplitHandle } from './DetailSplitHandle';
import { useDetailChatShare } from './useDetailChatShare';
import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Spin } from '@/components/ui/Spin';
import { isSameHumanIdentity } from '@/domain/userIdentity';
import { useBotAdvancedConfig } from '@/hooks/useBotAdvancedConfig';
import { useBotEditor } from '@/hooks/useBotEditor';
import { useBotWorkshopDetail } from '@/hooks/useBotWorkshopDetail';
import { useBotWorkshopEditorIdentity } from '@/hooks/useBotWorkshopEditorIdentity';
import { useDesktopFolder } from '@/hooks/useDesktopFolder';
import { useSpaceContext } from '@/hooks/useSpaceContext';
import { isServiceVerification } from '@/services/botWorkshop/botPolicy';
import { resolveBotRuntimeStage } from '@/services/botWorkshop/botRuntimeStage';
import { desktopCapabilityPolicy } from '@/services/botWorkshop/desktopCapabilityPolicy';
import { cn } from '@/utils/cn';
import React, { useEffect, useRef, useState } from 'react';
import { DetailHeader } from './DetailHeader';
import { DetailNavigation } from './DetailNavigation';
import { DetailPanelContent } from './DetailPanelContent';
import { moreTabs } from './detailTabs';
import { useHostingTabs } from './useHostingTabs';
import { Points } from '@/tracking/points';import { Tracert } from '@/utils/tracert';
import { markElementReady } from '@/tracking/perf';
const BotWorkshopDetailPage: React.FC = () => {
  const { id, ownerId, requestedEditable, runtimeStage, requestedTab, requestedMore } = useBotEditorAddress();
  const openDesktopFolder = useDesktopFolder(id);
  const currentSpaceId = useSpaceContext((state) => state.currentSpaceId);
  const requestIdentity = useBotWorkshopEditorIdentity();
  const detail = useBotWorkshopDetail(id, requestedEditable, requestIdentity.ready, ownerId, requestIdentity.userId);
  const verifying =
    !!detail.bot &&
    detail.bot.serviceMode === 'service' &&
    (runtimeStage === 'verify' || isServiceVerification(detail.bot));
  const personalLock = usePersonalBotEditLock(detail.bot, requestIdentity.userId, requestedEditable);
  const editable = requestedEditable && !verifying && !personalLock.blocked;
  // 查看模式下预发(prestable)与运行态保持一致的只读体验:锁定横幅与整页禁用
  // 仅在请求编辑时生效;查看模式由 editable=false 自然只读,可浏览但不能改。
  const panelLocked = (verifying && requestedEditable) || personalLock.blocked;
  // Editing a service Bot must execute against its draft configuration. Keep
  // explicit verification and ordinary online views on their requested stages.
  const debugRuntimeStage = verifying
    ? 'verify'
    : requestedEditable
    ? 'draft'
    : runtimeStage ?? (detail.bot ? resolveBotRuntimeStage(detail.bot.lifecycle) : undefined);
  const addressedOwnerId = ownerId ?? detail.bot?.ownerId;
  const isOwner = isSameHumanIdentity(addressedOwnerId, requestIdentity.userId);
  const { panels, additionalTabs } = useBotEditorPanels();
  // 可见更多配置项在 useHostingTabs 之前算好:作为 ?more= 深链的白名单传入。
  const desktopPolicy = desktopCapabilityPolicy(detail.bot?.deployment ?? '', detail.bot?.runtime.engine ?? '');
  const visibleMoreTabs = moreTabs.filter(
    (item) =>
      ({
        engine: desktopPolicy.engineConfig && isOwner,
        md: desktopPolicy.markdown,
        node: desktopPolicy.nodes,
        channel: desktopPolicy.channels,
        screen: desktopPolicy.screens,
      }[item.key]),
  );
  const { tab, setTab, more, setMore, hostingAllowed, visibleMainTabs } = useHostingTabs(
    id,
    requestIdentity.userId,
    detail.bot,
    isOwner,
    false,
    additionalTabs,
    JSON.stringify([addressedOwnerId, runtimeStage, currentSpaceId]),
    requestedTab,
    visibleMoreTabs,
    requestedMore,
  );
  const editor = useBotEditor(
    id,
    detail.bot?.serviceMode === 'service',
    currentSpaceId === undefined ? undefined : String(currentSpaceId),
    requestIdentity.ready && detail.bot?.id === id,
    addressedOwnerId,
    isOwner,
    detail.bot?.deployment,
    detail.bot?.runtime.engine,
    // 试运行验证/查看均只读:写路径由 editorReadonlyGate 单点拒绝,面板仅剩 disabled 表达。
    editable,
    debugRuntimeStage,
    tab === 'resource' && !more,
  );
  const advanced = useBotAdvancedConfig(
    id,
    requestIdentity.ready && !!detail.bot,
    addressedOwnerId,
    desktopPolicy.markdown,
    desktopPolicy.channels && more === 'channel',
    detail.bot?.serviceMode === 'service' ? runtimeStage ?? resolveBotRuntimeStage(detail.bot.lifecycle) : 'draft',
    editable,
  );
  const ExtensionPanel = panels.find((panel) => `extension:${panel.id}` === tab)?.Panel;
  const [debugOpen, setDebugOpen] = useState(true); const [debugFullscreen, setDebugFullscreen] = useState(false);
  // 左右分栏可拖拽:chatShare 为右侧调试对话占比(下限 50% 即现行宽度),拖拽期间关过渡并锁全局光标。
  const mainRef = useRef<HTMLElement | null>(null);
  const [chatShare, setChatShare, resetChatShare] = useDetailChatShare();
  const [splitDragging, setSplitDragging] = useState(false);
  useEffect(() => {
    if (!splitDragging) return;
    const { body } = document;
    const prevCursor = body.style.cursor;
    const prevUserSelect = body.style.userSelect;
    body.style.cursor = 'col-resize';
    body.style.userSelect = 'none';
    return () => {
      body.style.cursor = prevCursor;
      body.style.userSelect = prevUserSelect;
    };
  }, [splitDragging]);
  useEffect(() => {
    setDebugOpen(true);
    setDebugFullscreen(false);
  }, [id]);
  // 进入引擎配置面板即拉取配置:点击与 ?more=engine 深链等价,由 load 的 loaded/loading 防抖兜住幂等。
  useEffect(() => {
    if (more === 'engine') void editor.loadEngineConfig();
  }, [more]);
  // page_ready 证据：Bot 详情编辑面板挂载（详情数据由 useBotWorkshopDetail 回执）。
  useEffect(() => {
    markElementReady('editor-panel-ready');
  }, []);
  if (!id)
    return (
      <Empty
        title="缺少 Bot 标识"
        description="请从 Bot 管理重新进入。"
        action={<Button onClick={detail.back}>返回 Bot 管理</Button>}
      />
    );
  if (requestIdentity.loading) return <Spin tip="正在获取当前用户身份…" />;
  if (requestIdentity.error)
    return (
      <Empty
        title="无法加载用户身份"
        description={requestIdentity.error}
        action={<Button onClick={detail.back}>返回 Bot 管理</Button>}
      />
    );
  if (detail.loading) return <Spin tip="加载 Bot 配置…" />;
  if (detail.error || !detail.bot)
    return (
      <Empty
        title="无法查看 Bot"
        description={detail.error ?? 'Bot 不存在或无权访问'}
        action={<Button onClick={detail.back}>返回 Bot 管理</Button>}
      />
    );
  const bot = detail.bot;
  return (
    // 左右分栏:右侧调试对话整列到顶(与 header 同一起点);"调试对话/返回"按钮
    // 随 DetailHeader 只占据左侧标题区,天然位于该区域最右端。
    // 拖拽分割线时右列按 chatShare 定 flexBasis,左列用剩余宽度(basis+grow);
    // 对话区隐藏(<lg 或收起)时左列的 grow 自动回填整行。
    <main ref={mainRef} className="bot-editor-shell flex h-full min-h-0 bg-background">
      <div
        className={cn(
          'flex h-full min-w-0 flex-1 flex-col',
          debugFullscreen && 'hidden',
        )}
        style={{ flexBasis: `${((1 - chatShare) * 100).toFixed(2)}%` }}
      >
        <DetailHeader
          bot={bot}
          runtimeStage={runtimeStage}
          editable={editable}
          isOwner={isOwner}
          debugOpen={debugOpen}
          saving={detail.saving}
          onBack={detail.back}
          onOpenDebug={() => setDebugOpen(true)}
          onSaveBasic={async (input) => {
            Tracert.click(Points.botWorkshop.saveConfig, { bot_id: id }); await detail.save(input);
          }}
          onReload={() => void detail.retry()}
        />
        {personalLock.enabled && (
          <div className="flex items-center gap-3 border-b border-divider bg-muted px-6 py-3 text-sm">
            <span className="flex-1 text-muted-foreground">
              {personalLock.error ?? (personalLock.loading ? '正在检查编辑权限和锁…' :
                !personalLock.state?.canEdit ? '你尚无编辑权限，请返回 Bot 管理申请协作权限。' :
                personalLock.blocked ? '当前为只读，请获取编辑锁后再修改。' :
                personalLock.state?.needLock ? '修改将作用于当前个人 Bot；请保存后释放编辑锁。' : '当前可编辑，修改将作用于当前个人 Bot。')}
            </span>
            {personalLock.error ? <Button variant="ghost" onClick={() => void personalLock.refresh()}>重试</Button> : null}
            {personalLock.state ? <BotEditLockAction
              bot={{ ...bot, lock: personalLock.state.lock, needsEditLock: personalLock.state.needLock,
                hasCollaborators: personalLock.state.hasCollaborators }}
              canManageLock={personalLock.state.canEdit}
              onClaimLock={personalLock.claim}
              onReleaseLock={personalLock.release}
            /> : null}
          </div>
        )}
        {isOwner && !panelLocked && bot.expertOriginName && <ExpertCreationDetails key={bot.id} botId={bot.id} />}
        <div className="flex min-h-0 flex-1 overflow-hidden">
          <DetailNavigation
            hidden={debugFullscreen}
            mainTabs={visibleMainTabs}
            moreTabs={visibleMoreTabs}
            activeTab={tab}
            activeMore={more}
            onTabChange={(nextTab) => {
              setTab(nextTab);
              setMore(undefined);
            }}
            onMoreChange={setMore}
          />
          <section
            className={cn(
              // @container:面板网格(BotWorkshop/Editor 内 @min-[] 变体)按左列实测宽度换列,
              // 分割线拖宽/收窄时内容自适应,不再依赖视口断点。
              'app-scrollbar @container min-w-0 flex-1 overflow-y-auto bg-background lg:max-w-none',
              // 去掉旧版的 lg:w-[56%] 定宽:flex-1 撑满左列,面板 header/内容右缘
              // 才能与上方 bot 名称所在 header 对齐;竖分割线改由 DetailSplitHandle 统一绘制。
              debugFullscreen && 'hidden',
            )}
          >
            {verifying && requestedEditable ? (
              <p className="border-b border-divider bg-muted px-6 py-3 text-sm text-muted-foreground">
                试运行验证中，配置已锁定；请在右侧对话区验证 Bot。
              </p>
            ) : null}
            {/* 只读不变式(bot-detail-readonly-invariant):安全由 editorReadonlyGate 单点承担后,
                整页蒙层(disabled + pointer-events/降不透明度)不再必要——试运行验证与查看
                共享同一浏览形态,横幅是唯一差异;控件 disabled 表达仍由 editable 传导。
                保留 fieldset(隐式 role=group)承载配置面板的无障碍分组语义。 */}
            <fieldset
              // h-full 定高:Chromium 下 fieldset 内的百分比高度(min-h-full)不生效,
              // 不给 fieldset 定高时面板内容不到底、分割线接不了页底(headless 实测 fieldset 内 min-height:100% 解析为 auto)。
              className="h-full min-w-0 border-0 p-0"
            >
              <DetailPanelContent
                authenticatedUserId={requestIdentity.ready ? requestIdentity.userId : undefined}
                bot={bot}
                editor={editor}
                advanced={advanced}
                desktopPolicy={desktopPolicy}
                more={more}
                tab={tab}
                hostingAllowed={hostingAllowed}
                editable={editable}
                isOwner={isOwner}
                ExtensionPanel={ExtensionPanel}
                currentSpaceId={currentSpaceId}
                runtimeStage={runtimeStage}
                ownerId={addressedOwnerId}
                onOpenFolder={openDesktopFolder}
              />
            </fieldset>
          </section>
          </div>
      </div>
      {debugOpen && !debugFullscreen ? (
        <DetailSplitHandle
          containerRef={mainRef}
          share={chatShare}
          dragging={splitDragging}
          onShareChange={setChatShare}
          onShareReset={resetChatShare}
          onDraggingChange={setSplitDragging}
        />
      ) : null}
      {debugOpen ? (
        <DetailDebugChat
          authenticatedUserId={requestIdentity.ready ? requestIdentity.userId ?? null : null}
          key={`${bot.id}:${debugRuntimeStage ?? bot.lifecycle}`}
          bot={bot}
          runtimeStage={debugRuntimeStage}
          ownerId={addressedOwnerId}
          // 查看正式运行的 service Bot 时调试面板只读回看,直接对话请走"对话"页。
          composerDisabled={debugRuntimeStage === 'online' && bot.serviceMode === 'service'}
          composerDisabledPlaceholder="正式运行的服务Bot请在“对话”中使用"
          fullscreen={debugFullscreen}
          widthShare={chatShare}
          resizing={splitDragging}
          onClose={() => {
            setDebugOpen(false);
            setDebugFullscreen(false);
          }}
          onToggleFullscreen={() => setDebugFullscreen((current) => !current)}
          // 调试对话一轮结束即重拉已加载资源目录：teclaw 引擎以运行容器为文件源，
          // 对话产出的文件没有推送通道，不重拉就只能等退出页面重进才可见。
          onAssistantTurnSettled={() => void editor.refreshResources()}
        />
      ) : null}
    </main>
  );
};
export default BotWorkshopDetailPage;
