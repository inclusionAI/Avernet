import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Drawer, DrawerContent, DrawerDescription, DrawerHeader, DrawerTitle } from '@/components/ui/Drawer';
import { Empty } from '@/components/ui/Empty';
import { Spin } from '@/components/ui/Spin';
import type { ServicePublication, ServicePublicationAction } from '@/domain/botEditor';
import { serviceBotStageLabel } from '@/domain/botWorkshop';
import { publicationActionLabel, publicationStatusLabel } from '@/hooks/useBotPublicationMenu';
import { useServicePublications } from '@/hooks/useServicePublications';
import type { BotDomain } from '@/services/botWorkshop';
import { AlertTriangle, ArrowRight, ExternalLink, RefreshCw, RotateCw, Undo2 } from 'lucide-react';
import { Points } from '@/tracking/points';
import { Tracert } from '@/utils/tracert';
import { toast } from 'sonner';

/** 失败详情时间展示；输入异常时原样透传。 */
function formatDeploymentTime(value?: string): string {
  if (!value) return '暂无记录';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

/** 部署目标阶段的中文标签；未收录的原始值透传。 */
const deploymentTargetLabel = (target?: string): string => {
  if (target === 'prestable' || target === 'staging') return serviceBotStageLabel.verify;
  if (target === 'running' || target === 'online') return serviceBotStageLabel.online;
  return target ?? '-';
};

/**
 * 失败诊断块：结论先行（部署失败 + 失败时间），元数据弱化为一行小字，
 * 失败原因按后端日志片段的形态渲染——等宽字体落在红调纸面的白色内衬上。
 */
function DeploymentFailureBlock({
  target,
  startedAt,
  finishedAt,
  errorMessage,
}: {
  target?: string;
  startedAt?: string;
  finishedAt?: string;
  errorMessage?: string;
}) {
  return (
    <div className="rounded-lg border border-destructive/20 bg-destructive/5 p-3">
      <div className="flex items-center gap-1.5 text-xs font-medium text-destructive">
        <AlertTriangle className="size-3.5 shrink-0" aria-hidden />
        <span>部署失败</span>
        {finishedAt ? <span className="font-normal text-muted-foreground">· {formatDeploymentTime(finishedAt)}</span> : null}
      </div>
      <div className="mt-1.5 flex flex-wrap gap-x-3 text-[11px] text-muted-foreground">
        <span>目标阶段:{deploymentTargetLabel(target)}</span>
        {startedAt ? <span>开始时间:{formatDeploymentTime(startedAt)}</span> : null}
      </div>
      <p className="mt-2 rounded-md bg-background px-2.5 py-2 font-mono text-xs leading-relaxed break-words whitespace-pre-wrap text-destructive">
        {errorMessage || '暂未获取到具体原因'}
      </p>
    </div>
  );
}

export function ServicePublicationDrawer({
  bot,
  onClose,
  onChanged,
}: {
  bot?: BotDomain;
  onClose: () => void;
  onChanged?: () => Promise<void>;
}) {
  const publications = useServicePublications(bot?.id, bot?.ownerId);
  const run = (action: ServicePublicationAction, item: ServicePublication) => {
    if (action === 'publish_staging') {
      Tracert.click(Points.botWorkshop.publishPre, { bot_id: bot?.id });
      return publications.advance('prestable');
    }
    if (action === 'publish_online') {
      Tracert.click(Points.botWorkshop.publishOnline, { bot_id: bot?.id });
      return publications.advance('online');
    }
    if (action === 'cancel_staging') return publications.cancel();
    if (action === 'offline') return publications.offline();
    if (action === 'retry') return publications.retry();
    if (action === 'reset_to_draft') {
      // 契约禁止对退回草稿自动抢锁（frontend-interaction.md §5）：他人持锁只提示持锁归属，不提交。
      if (bot?.lock?.status === 'other') {
        toast.error('该 Bot 正被他人编辑，暂时无法退回草稿。');
        return Promise.resolve();
      }
      return publications.resetToDraft(item.version, bot?.entityId).then(async () => {
        // 草稿已退回为终态事实；库存刷新失败单独提示，不引导重复提交。
        try {
          await onChanged?.();
        } catch {
          toast.error('已退回草稿，页面刷新失败，请重新加载');
        }
      });
    }
    if (action === 'upgrade')
      return publications.upgrade(item.publicationId).then(async () => {
        await onChanged?.();
      });
    return Promise.resolve();
  };
  const label: Record<ServicePublicationAction, string> = {
    ...publicationActionLabel,
    restart_publish: '重启发布',
    upgrade: '升级',
    delete: '删除草稿',
  };
  return (
    <Drawer
      open={Boolean(bot)}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DrawerContent size="lg">
        <DrawerHeader>
          <DrawerTitle>{bot?.name} · 服务发布</DrawerTitle>
          <DrawerDescription>发布、审批与阶段推进均使用服务 Bot Lifecycle OpenAPI。</DrawerDescription>
        </DrawerHeader>
        {publications.loading ? (
          <Spin tip="加载发布状态…" />
        ) : publications.items.length ? (
          <div className="space-y-4">
            {publications.items.map((item) => (
              <Card key={item.cardId}>
                <CardHeader>
                  <div>
                    <CardTitle>版本 V{item.version}</CardTitle>
                    <p className="mt-1 text-xs text-muted-foreground">更新于 {formatDeploymentTime(item.updatedAt)}</p>
                  </div>
                  <Badge
                    tone={
                      item.internalStatus === 'failed'
                        ? 'error'
                        : item.status === 'running'
                          ? 'success'
                          : item.status === 'deploying'
                            ? 'warning'
                            : 'neutral'
                    }
                  >
                    {item.internalStatus === 'failed' ? '部署失败' : publicationStatusLabel[item.status]}
                  </Badge>
                </CardHeader>
                <CardContent className="space-y-3">
                  {item.deployment?.status === 'failed' || item.internalStatus === 'failed' ? (
                    <DeploymentFailureBlock
                      target={item.deployment?.target}
                      startedAt={item.deployment?.startedAt}
                      finishedAt={item.deployment?.finishedAt}
                      errorMessage={item.deployment?.errorMessage}
                    />
                  ) : item.deployment ? (
                    <div className="rounded-lg bg-muted/50 p-3 text-xs text-muted-foreground">
                      <p className="m-0 font-medium text-foreground">部署进行中</p>
                      <p className="mt-1">目标阶段:{deploymentTargetLabel(item.deployment.target)}</p>
                      {item.deployment.errorMessage ? (
                        <p className="m-0 mt-1 text-destructive">{item.deployment.errorMessage}</p>
                      ) : null}
                    </div>
                  ) : null}
                  {item.approval?.required ? (
                    <div className="flex items-center justify-between rounded-lg border border-border p-3 text-xs">
                      <span>审批状态：{item.approval.status || '等待提交'}</span>
                      {item.approval.approvalUrl ? (
                        <Button
                          variant="ghost"
                          size="sm"
                          rightIcon={<ExternalLink className="size-3" />}
                          onClick={() => window.open(item.approval?.approvalUrl, '_blank', 'noopener,noreferrer')}
                        >
                          查看审批
                        </Button>
                      ) : null}
                    </div>
                  ) : null}
                  <div className="flex flex-wrap gap-2">
                    {item.internalStatus === 'failed' && item.version >= 1 ? (
                      <ConfirmDialog
                        title="退回草稿"
                        description={`确认将 V${item.version} 退回草稿？退回后可继续编辑，并按草稿流程重新发布。${
                          item.liveVersion
                            ? `该 Bot 已有正式运行版本 V${item.liveVersion}，退回期间该版本会继续服务。`
                            : ''
                        }`}
                        confirmText="确认退回"
                        onConfirm={() => run('reset_to_draft', item)}
                      >
                        <Button variant="secondary" size="sm" leftIcon={<Undo2 className="size-3" />}>
                          退回草稿
                        </Button>
                      </ConfirmDialog>
                    ) : null}
                    {item.availableActions
                      .filter((action) => action !== 'restart_publish' && action !== 'delete')
                      .map((action) => (
                        <ConfirmDialog
                          key={action}
                          title={label[action]}
                          description={
                            action === 'upgrade'
                              ? `将基于当前运行版本 V${item.version} 创建新的升级草稿，确认继续？`
                              : `确认对 V${item.version} 执行“${label[action]}”？`
                          }
                          confirmText={action === 'upgrade' ? '确认升级' : '确定'}
                          confirmVariant={
                            action === 'offline' || action === 'cancel_staging' ? 'destructive' : 'primary'
                          }
                          onConfirm={() => run(action, item)}
                        >
                          <Button
                            variant={
                              action === 'publish_staging' || action === 'publish_online' ? 'primary' : 'secondary'
                            }
                            size="sm"
                            leftIcon={
                              action === 'retry' || action === 'upgrade' ? (
                                <RotateCw className="size-3" />
                              ) : (
                                <ArrowRight className="size-3" />
                              )
                            }
                          >
                            {label[action]}
                          </Button>
                        </ConfirmDialog>
                      ))}
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        ) : (
          <Empty title="暂无发布版本" description="服务 Bot 尚未返回可管理的发布版本。" />
        )}
        <div className="mt-4 flex justify-end">
          <Button
            variant="secondary"
            leftIcon={<RefreshCw className="size-4" />}
            onClick={() => void publications.reload()}
          >
            刷新状态
          </Button>
        </div>
      </DrawerContent>
    </Drawer>
  );
}
