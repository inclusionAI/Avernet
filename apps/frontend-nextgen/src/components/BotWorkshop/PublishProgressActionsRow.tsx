import { Button } from '@/components/ui/Button';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';

/**
 * 发布进度弹窗的操作按钮行（重试失败设备 / 重新发布 / 回滚），纯展示组件:
 * 显隐与可点性判定全部由父组件算好传入,这里只负责布局、disabled 与 tooltip
 * (含 disabled 按钮包 span 使 tooltip 仍能触发的兼容处理)。无可展示项时返回 null。
 */
export function PublishProgressActionsRow({
  deviceRetryWindow,
  showDeviceRetryButton,
  deviceRetryPending,
  onOpenDeviceRetry,
  showRestartPublishButton,
  restartPublishEnabled,
  restartPublishDisabledReason,
  onOpenRestartPublish,
  showRollbackButton,
  rollbackEligible,
  rollbackPending,
  canRollback,
  rollbackDisabledReason,
  onOpenRollback,
}: {
  /** 受理窗口期占位文案:仅需要展示"等待/待确认"提示,不再露出任何按钮。 */
  deviceRetryWindow: 'accepted' | 'pending-confirm' | undefined;
  showDeviceRetryButton: boolean;
  deviceRetryPending: boolean;
  /** 点击「重试失败设备」:清错误横幅并打开确认框。 */
  onOpenDeviceRetry: () => void;
  showRestartPublishButton: boolean;
  restartPublishEnabled: boolean;
  /** 不可点原因,决定 tooltip 内容;可点时无 tooltip。 */
  restartPublishDisabledReason: string | undefined;
  /** 点击「重新发布」:打开确认框。 */
  onOpenRestartPublish: () => void;
  showRollbackButton: boolean;
  rollbackEligible: boolean;
  rollbackPending: boolean;
  /** can-rollback 查询结果:undefined=在途(展示"检查中"tooltip)。 */
  canRollback: { canRollback: boolean; targetVersion?: number; reason?: string } | undefined;
  /** canRollback 报告的不可回滚原因(eligible=false 时露给 tooltip)。 */
  rollbackDisabledReason: string | undefined;
  /** 点击「回滚」:清错误横幅并打开确认框。 */
  onOpenRollback: () => void;
}) {
  if (!deviceRetryWindow && !showDeviceRetryButton && !showRestartPublishButton && !showRollbackButton) {
    return null;
  }
  return (
    <div className="flex items-center justify-end gap-1">
      {deviceRetryWindow ? (
        <span className="text-xs text-muted-foreground">
          {deviceRetryWindow === 'pending-confirm'
            ? '设备重试结果待确认，正在核实…'
            : '设备重试已受理，正在等待结果…'}
        </span>
      ) : showDeviceRetryButton ? (
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                className="min-w-[64px] justify-center font-bold text-blue-600 hover:text-blue-600"
                disabled={deviceRetryPending}
                onClick={onOpenDeviceRetry}
              >
                重试失败设备
              </Button>
            </TooltipTrigger>
            <TooltipContent>
              仅重试符合条件的失败设备，已成功设备保持不变
            </TooltipContent>
          </Tooltip>
        </TooltipProvider>
      ) : null}
      {showRestartPublishButton ? (
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <span tabIndex={restartPublishEnabled ? undefined : 0}>
                <Button
                  variant="ghost"
                  size="sm"
                  className={`min-w-[64px] justify-center text-blue-600 hover:text-blue-600 ${
                    restartPublishEnabled ? 'font-bold' : ''
                  }`}
                  disabled={!restartPublishEnabled}
                  onClick={onOpenRestartPublish}
                >
                  重新发布
                </Button>
              </span>
            </TooltipTrigger>
            {restartPublishDisabledReason ? (
              <TooltipContent>{restartPublishDisabledReason}</TooltipContent>
            ) : null}
          </Tooltip>
        </TooltipProvider>
      ) : null}
      {showRollbackButton ? (
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              {/* span wrapper so the tooltip fires on a disabled button
                  (disabled buttons swallow pointer events in some browsers). */}
              <span
                tabIndex={canRollback === undefined || !rollbackEligible ? 0 : undefined}
              >
                <Button
                  variant="ghost"
                  size="sm"
                  className="min-w-[64px] justify-center font-bold text-destructive hover:text-destructive"
                  disabled={!rollbackEligible || rollbackPending}
                  onClick={onOpenRollback}
                >
                  回滚
                </Button>
              </span>
            </TooltipTrigger>
            {canRollback === undefined ? (
              <TooltipContent>正在检查是否可回滚…</TooltipContent>
            ) : !rollbackEligible ? (
              <TooltipContent>
                {rollbackDisabledReason || '当前版本不可回滚'}
              </TooltipContent>
            ) : null}
          </Tooltip>
        </TooltipProvider>
      ) : null}
    </div>
  );
}
