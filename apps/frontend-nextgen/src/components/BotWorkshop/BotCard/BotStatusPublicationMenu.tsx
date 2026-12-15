import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/Popover';
import type { ServicePublication } from '@/domain/botEditor';
import {
  isPublicationMenuAction,
  publicationActionLabel,
  publicationStatusLabel,
  useBotPublicationMenu,
  type PublicationMenuAction,
  type ServicePublishMode,
} from '@/hooks/useBotPublicationMenu';
import type { BotDomain } from '@/services/botWorkshop';
import { ChevronDown, ExternalLink } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { isPublishDeploying, publicationManagementAvailability, shouldSkipTrialPublishFileCheck } from './botManagementPolicy';
import { TrialPublishFileCheckModal } from './TrialPublishFileCheckModal';

interface Props {
  bot: BotDomain;
  children: ReactNode;
  onPublicationChanged?: () => Promise<void>;
  onPublicationGateBlocked?: (bot: BotDomain) => void;
  onViewPublishProgress?: (bot: BotDomain, publicationId: number, internalStatus?: string, version?: number) => void;
}

/** 状态下拉直接提供当前版本可执行的操作，确认后调用原生命周期接口。 */
export function BotStatusPublicationMenu({
  bot,
  children,
  onPublicationChanged,
  onPublicationGateBlocked,
  onViewPublishProgress,
}: Props) {
  const [open, setOpen] = useState(false);
  const [selection, setSelection] = useState<{ item: ServicePublication; action: PublicationMenuAction }>();
  /** Online publish batch strategy. Defaults to the existing all-auto mode. */
  const [publishMode, setPublishMode] = useState<ServicePublishMode>('auto');
  /** publish_staging 确认后进入的发布文件数预检目标（OpenSpec add-servicebot-trial-publish-file-check-nextgen） */
  const [trialCheck, setTrialCheck] = useState<ServicePublication | undefined>();
  const closeTimer = useRef<ReturnType<typeof setTimeout>>();
  const openedByHover = useRef(false);
  const cancelClose = () => clearTimeout(closeTimer.current);
  const scheduleClose = () => {
    cancelClose();
    closeTimer.current = setTimeout(() => setOpen(false), 150);
  };
  useEffect(() => () => clearTimeout(closeTimer.current), []);
  const publication = publicationManagementAvailability(bot);
  const enabled = bot.serviceMode === 'service' && publication.visible && Boolean(onPublicationChanged);
  const menu = useBotPublicationMenu(bot, enabled && open, onPublicationChanged);
  if (!enabled) return <>{children}</>;

  const disabledReason =
    bot.lock?.status === 'other' ? '该 Bot 正被他人编辑，暂时无法执行发布操作。' : publication.disabledReason;
  const actionable = menu.items.filter(
    (item) => item.availableActions.some(isPublicationMenuAction) || item.approval?.approvalUrl,
  );
  // 发布流部署中(草稿→试运行 VALIDATE_PUB / 试运行→正式运行 ONLINE_PUB)、试运行(prestable)
  // 已正式运行的 service bot 展示「查看发布单」。失败生命周期同样展示(须菜单加载到
  // internalStatus=failed 的目标发布单)——失败明细(逐台 code+message)与失败回滚都宿主在该
  // 弹窗里(service-bot-retry-failed-devices;设备级重试入口联调期暂停,见 deviceRetryFeature)。
  // 升级草稿的部署(BUILDING/BUILT)不展示——那是草稿实例构建,没有发布单,按原行为 disable。
  const showViewPublishProgress =
    bot.serviceMode === 'service' &&
    (isPublishDeploying(bot) ||
      bot.lifecycle === 'running' ||
      bot.lifecycle === 'prestable' ||
      (bot.lifecycle === 'failed' && menu.items[0]?.internalStatus === 'failed')) &&
    Boolean(onViewPublishProgress) &&
    !menu.loading;
  const targetPublicationId = menu.items[0]?.publicationId;
  const targetInternalStatus = menu.items[0]?.internalStatus;
  const targetPublicationVersion = menu.items[0]?.version;
  return (
    <div className="inline-flex" onClick={(event) => event.stopPropagation()}>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            variant="ghost"
            size="sm"
            aria-label={`${bot.name} 发布状态`}
            className="-ml-2 h-7 gap-1 rounded-md px-2 hover:bg-muted data-[state=open]:bg-muted"
            onMouseEnter={() => {
              cancelClose();
              openedByHover.current = true;
              setOpen(true);
            }}
            onMouseLeave={scheduleClose}
            onClick={(event) => {
              event.stopPropagation();
              cancelClose();
              openedByHover.current = false;
            }}
          >
            {children}
            <ChevronDown
              className={`size-3.5 text-muted-foreground transition-transform ${open ? 'rotate-180' : ''}`}
            />
          </Button>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          className="w-60 p-1"
          onMouseEnter={cancelClose}
          onMouseLeave={scheduleClose}
          onOpenAutoFocus={(event) => {
            if (openedByHover.current) event.preventDefault();
          }}
          onCloseAutoFocus={(event) => {
            if (openedByHover.current) event.preventDefault();
          }}
          onClick={(event) => event.stopPropagation()}
        >
          {/* 失败原因置顶展示已下线（2026-12-15 拍板）：失败明细统一宿主在「查看发布单」
              弹窗（逐台 code+message，来源 lifecycle failure.devices），状态菜单不再渲染
              deployment.errorMessage，避免同一信息三处出现。 */}
          {showViewPublishProgress && targetPublicationId ? (
            <Button
              variant="ghost"
              size="sm"
              className="w-full justify-start"
              onClick={() => {
                cancelClose();
                setOpen(false);
                onViewPublishProgress?.(bot, targetPublicationId, targetInternalStatus, targetPublicationVersion);
              }}
            >
              查看发布单
            </Button>
          ) : null}
          {/* 发布流部署中(有发布单可查)在 loading 时不展示「Bot 部署中…」文案,
              和其他阶段一样走「正在加载可用操作…」;升级草稿部署(BUILDING/BUILT)
              保留原 disable 文案,且不露查看发布单/提交试运行。 */}
          {disabledReason && !isPublishDeploying(bot) ? (
            <p className="m-0 px-2 py-2 text-xs text-muted-foreground">{disabledReason}</p>
          ) : menu.loading ? (
            <p role="status" className="m-0 px-2 py-2 text-xs text-muted-foreground">
              正在加载可用操作…
            </p>
          ) : menu.error ? (
            <div className="p-2 text-xs text-muted-foreground">
              发布状态加载失败
              <Button size="sm" variant="ghost" onClick={() => void menu.reload()}>
                重试
              </Button>
            </div>
          ) : !actionable.length ? (
            showViewPublishProgress ? null : (
              <p className="m-0 px-2 py-2 text-xs text-muted-foreground">当前暂无可执行操作</p>
            )
          ) : (
            actionable.map((item) => (
              <div key={item.cardId} className="py-1">
                {/* 失败原因不在本菜单渲染（2026-12-15 下线）：明细见「查看发布单」弹窗。 */}
                {item.approval?.required ? (
                  <p className="m-0 px-2 py-1 text-xs text-muted-foreground">
                    审批状态：{item.approval.status || '等待提交'}
                  </p>
                ) : null}
                {item.availableActions.filter(isPublicationMenuAction).map((action) => (
                  <Button
                    key={action}
                    variant="ghost"
                    size="sm"
                    disabled={menu.pending}
                    className={`w-full justify-start ${
                      action === 'offline' || action === 'cancel_staging'
                        ? 'text-destructive hover:text-destructive'
                        : ''
                    }`}
                    onClick={() => {
                      cancelClose();
                      // 提交试运行不经确认框：发布文件数预检弹窗自身承担「是否提交」
                      // 的决策位（提醒/失败态都没有静默提交出口），点菜单即进预检。
                      if (action === 'publish_staging') {
                        setOpen(false);
                        // OpenClaw 和 Coding 引擎做文件数预检；
                        // 其余引擎直走既有提交通道（评测门/最新性守卫照常生效）
                        if (shouldSkipTrialPublishFileCheck(bot)) {
                          void menu.run('publish_staging', item).then((result) => {
                            if (result === 'blocked') onPublicationGateBlocked?.(bot);
                          });
                          return;
                        }
                        setTrialCheck(item);
                        return;
                      }
                      if (action === 'publish_online') setPublishMode('auto');
                      setSelection({ item, action });
                      setOpen(false);
                    }}
                  >
                    {publicationActionLabel[action]}
                  </Button>
                ))}
                {/*「退回草稿」不再自渲染：后端对最新失败记录下发 reset_to_draft
                    动作（OpenSpec add-reset-draft-newer-version-guard），旧失败
                    版本卡因守卫不下发该动作，入口按 availableActions 统一渲染。 */}
                {item.approval?.approvalUrl ? (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="w-full justify-start"
                    rightIcon={<ExternalLink className="size-3" />}
                    onClick={() => window.open(item.approval!.approvalUrl, '_blank', 'noopener,noreferrer')}
                  >
                    查看审批
                  </Button>
                ) : null}
              </div>
            ))
          )}
        </PopoverContent>
      </Popover>
      <ConfirmDialog
        open={Boolean(selection)}
        loading={menu.pending}
        title={selection ? publicationActionLabel[selection.action] : '确认操作'}
        description={
          selection
            ? selection.action === 'reset_to_draft'
              ? `确认将「${bot.name}」V${selection.item.version} 退回草稿？退回后可继续编辑，并按草稿流程重新发布。${
                  selection.item.liveVersion
                    ? `该 Bot 已有正式运行版本 V${selection.item.liveVersion}，退回期间该版本会继续服务。`
                    : ''
                }`
              : `确认对「${bot.name}」V${selection.item.version}（${
                  publicationStatusLabel[selection.item.status]
                }）执行“${publicationActionLabel[selection.action]}”？${
                  selection.action === 'offline'
                    ? '下线后该服务将不可用。'
                    : selection.action === 'upgrade'
                    ? '将基于此版本创建新的升级草稿。'
                    : ''
                }`
            : undefined
        }
        confirmText={selection ? publicationActionLabel[selection.action] : '确定'}
        body={
          selection?.action === 'publish_online' ? (
            <fieldset className="space-y-2 rounded-lg border border-border p-3 text-left">
              <legend className="px-1 text-sm font-medium">发布模式</legend>
              <label className="flex cursor-pointer items-start gap-2 text-sm">
                <input
                  type="radio"
                  className="mt-0.5"
                  name="service-publish-mode"
                  value="auto"
                  checked={publishMode === 'auto'}
                  onChange={() => setPublishMode('auto')}
                />
                <span>
                  自动模式（默认）
                  <span className="block text-xs text-muted-foreground">
                    每批完成后自动推进，直至发布到正式运行。
                  </span>
                </span>
              </label>
              <label className="flex cursor-pointer items-start gap-2 text-sm">
                <input
                  type="radio"
                  className="mt-0.5"
                  name="service-publish-mode"
                  value="manual"
                  checked={publishMode === 'manual'}
                  onChange={() => setPublishMode('manual')}
                />
                <span>
                  手动模式
                  <span className="block text-xs text-muted-foreground">
                    每批完成后停在「待确认」，在发布进度弹窗确认推进下一批。
                  </span>
                </span>
              </label>
            </fieldset>
          ) : undefined
        }
        confirmVariant={
          selection?.action === 'offline' || selection?.action === 'cancel_staging' ? 'destructive' : 'primary'
        }
        onCancel={() => setSelection(undefined)}
        onConfirm={async () => {
          if (!selection) return;
          const result = await menu.run(
            selection.action,
            selection.item,
            selection.action === 'publish_online' ? { publishMode } : undefined,
          );
          if (result === 'success' || result === 'blocked') setSelection(undefined);
          if (result === 'blocked') onPublicationGateBlocked?.(bot);
        }}
      />
      {trialCheck ? (
        <TrialPublishFileCheckModal
          open
          bot={bot}
          submitting={menu.pending}
          onProceed={async () => {
            // 单点复用 menu.run：评测门 precheck、发布状态最新性守卫、成功后的
            // 埋点（publishPre）与列表刷新全部自动继承；受理后关闭预检弹窗。
            const result = await menu.run('publish_staging', trialCheck);
            if (result === 'success' || result === 'blocked') setTrialCheck(undefined);
            if (result === 'blocked') onPublicationGateBlocked?.(bot);
            return result;
          }}
          onClose={() => setTrialCheck(undefined)}
        />
      ) : null}
    </div>
  );
}
