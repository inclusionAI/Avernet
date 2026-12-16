import { isTeamPersonalCollaborationBot, canEnterPersonalBotEditorAfterLock } from '@/services/botWorkshop/botPolicy';
import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import type { BotDomain } from '@/services/botWorkshop';
import { Lock, LockOpen } from 'lucide-react';

export function BotEditLockAction({
  bot,
  onClaimLock,
  onReleaseLock,
  canManageLock = true,
}: {
  bot: BotDomain;
  onClaimLock?: (bot: BotDomain) => Promise<void>;
  onReleaseLock?: (bot: BotDomain) => Promise<void>;
  /** 当前用户具备编辑 standing（Owner / 显式协作者）。缺省 true 保持既有调用点行为；
   *  false 时锁操作渲染为禁用态——空间可见 ≠ 协作身份，无 standing 的抢锁请求
   *  会被后端以权限拒绝（防枚举 404）。 */
  canManageLock?: boolean;
}) {
  const lock = bot.lock;
  const retired = ['released', 'upgraded'].includes(bot.rawPublishStatus?.toLowerCase() ?? '');
  if (
    (bot.serviceMode !== 'service' && !isTeamPersonalCollaborationBot(bot)) || bot.lifecycle === 'deploying' || retired ||
    (!lock && !bot.needsEditLock && !bot.hasCollaborators)
  ) return null;
  const enterEditor = bot.lifecycle === 'draft' || canEnterPersonalBotEditorAfterLock(bot);
  if (!canManageLock) {
    const holder = lock?.holderName || lock?.holderUserId;
    return (
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="inline-flex">
              <Button
                variant="ghost"
                size="sm"
                className="h-6 px-1 text-xs text-muted-foreground cursor-not-allowed"
                leftIcon={lock ? <Lock className="size-3.5" /> : <LockOpen className="size-3.5" />}
                aria-label={`${holder ? `${holder} 正在编辑` : '已锁定'}：${bot.name}（你尚无协作权限）`}
                disabled
              >
                {holder ? `${holder} 编辑中` : '需协作权限'}
              </Button>
            </span>
          </TooltipTrigger>
          <TooltipContent>
            {holder ? `${holder} 正在编辑该 Bot。` : ''}你尚无该 Bot 的协作权限，编辑需先申请编辑权限
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
    );
  }
  const mine = lock?.status === 'mine';
  const other = lock?.status === 'other';
  const holder = lock?.holderName || lock?.holderUserId || '其他协作者';
  const timeText = lock?.lockedAt ? `（锁定时间：${lock.lockedAt}）` : '';
  const label = mine ? '释放锁' : other ? '抢锁' : '获取锁';
  const tooltip = mine
    ? `你正在编辑${timeText}，点击可释放`
    : other
    ? `正在由 ${holder} 编辑中${timeText}，点击可抢占`
    : '当前无人持锁，获取后可编辑';
  return (
    <span onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()}>
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="inline-flex">
              <ConfirmDialog
                title={mine ? '释放编辑锁' : other ? '该 Bot 正在被编辑' : '获取编辑锁'}
                description={
                  <span className="space-y-2">
                    <span className="block">
                      {mine
                        ? `释放「${bot.name}」的编辑锁后，其他协作者可以获取锁${enterEditor ? '并编辑' : ''}。`
                        : other
                        ? `当前「${bot.name}」正由 ${holder} 编辑中。`
                        : `确认获取「${bot.name}」的编辑锁${enterEditor ? '并进入编辑' : ''}？`}
                    </span>
                    {lock?.lockedAt ? (
                      <span className="block text-muted-foreground">锁定时间：{lock.lockedAt}</span>
                    ) : null}
                    {other ? (
                      <span className="block">抢占后对方将无法继续保存当前编辑内容，确认要抢锁{enterEditor ? '并进入编辑' : ''}吗？</span>
                    ) : null}
                    {mine ? (
                      <span className="block">请先保存其他标签页中尚未提交的修改，释放后继续保存可能失败。</span>
                    ) : null}
                  </span>
                }
                confirmText={mine ? '确认释放' : `${other ? '抢锁' : '获取锁'}${enterEditor ? '并编辑' : ''}`}
                cancelText={other ? '先不抢锁' : '取消'}
                confirmVariant={other ? 'destructive' : 'primary'}
                onConfirm={() => (mine ? onReleaseLock?.(bot) : onClaimLock?.(bot))}
                disabled={mine ? !onReleaseLock : !onClaimLock}
              >
                <Button
                  variant="ghost"
                  size="sm"
                  className={`h-6 px-1 text-xs ${other ? 'text-destructive' : 'text-primary'}`}
                  disabled={mine ? !onReleaseLock : !onClaimLock}
                  aria-label={other ? `抢占 ${bot.name} 的编辑锁` : `${label}：${bot.name}`}
                  leftIcon={lock ? <Lock className="size-3.5" /> : <LockOpen className="size-3.5" />}
                >
                  {label}
                </Button>
              </ConfirmDialog>
            </span>
          </TooltipTrigger>
          <TooltipContent>{tooltip}</TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </span>
  );
}
