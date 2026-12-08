import { history, useLocation } from '@umijs/max';
import { Info, RefreshCw } from 'lucide-react';
import React, { useEffect } from 'react';

import { BotSubpageShell } from '@/components/BotWorkshop/BotSubpageShell';
import { HealthCheckView } from '@/components/BotWorkshop/BotHealthCheckDrawer/HealthCheckView';
import { PatchPreviewModal } from '@/components/BotWorkshop/BotHealthCheckDrawer/components/PatchPreviewModal';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Spin } from '@/components/ui/Spin';
import type { BotHealthOverallStatus } from '@/domain/botHealthCheck';
import { useBotHealthCheck } from '@/hooks/useBotHealthCheck';
import { useBotWorkshopDetail } from '@/hooks/useBotWorkshopDetail';
import { useBotWorkshopRequestIdentity } from '@/hooks/useBotWorkshopEditorIdentity';
import { botHealthCheckService } from '@/services/botHealthCheck';

const overallMeta: Record<
  BotHealthOverallStatus,
  { label: string; tone: 'neutral' | 'primary' | 'success' | 'warning' | 'error' }
> = {
  healthy: { label: '健康', tone: 'success' },
  warning: { label: '需关注', tone: 'warning' },
  critical: { label: '异常', tone: 'error' },
  scanning: { label: '检测中', tone: 'primary' },
  unknown: { label: '暂无结果', tone: 'neutral' },
};

const BotHealthCheckPage: React.FC = () => {
  const params = new URLSearchParams(useLocation().search);
  const id = params.get('id');
  const requestIdentity = useBotWorkshopRequestIdentity();
  const detail = useBotWorkshopDetail(id, false, requestIdentity.ready);
  const healthCheck = useBotHealthCheck();
  const { openHealthCheck, target } = healthCheck;

  useEffect(() => {
    if (!id || !detail.bot || !requestIdentity.ready || !requestIdentity.userId || target?.botId === detail.bot.id) {
      return;
    }
    const nextTarget = botHealthCheckService.toTarget(detail.bot, requestIdentity.userId);
    if (!nextTarget) return;
    openHealthCheck(nextTarget);
  }, [id, detail.bot, requestIdentity.ready, requestIdentity.userId, target?.botId, openHealthCheck]);

  const meta = healthCheck.summary ? overallMeta[healthCheck.summary.overallStatus] : undefined;
  const bot = detail.bot;

  if (!id) {
    return (
      <Empty
        title="缺少 Bot 标识"
        description="请从 Bot 管理重新进入。"
        action={<Button onClick={() => history.push('/bot-workshop')}>返回 Bot 管理</Button>}
      />
    );
  }

  if (requestIdentity.loading) return <Spin tip="正在获取当前用户身份…" />;
  if (requestIdentity.error)
    return (
      <Empty
        title="无法加载用户身份"
        description={requestIdentity.error}
        action={<Button onClick={() => history.push('/bot-workshop')}>返回 Bot 管理</Button>}
      />
    );
  if (detail.loading) return <Spin tip="加载 Bot 配置…" />;
  if (detail.error || !bot)
    return (
      <Empty
        title="无法查看 Bot"
        description={detail.error ?? 'Bot 不存在或无权访问'}
        action={<Button onClick={() => history.push('/bot-workshop')}>返回 Bot 管理</Button>}
      />
    );

  return (
    <BotSubpageShell
      onBack={() => history.push('/bot-workshop')}
      botName={bot.name}
      title={bot.name}
      subtitle={`${bot.runtime.engine} · ${bot.deployment === 'local' ? '本地' : '云端'}`}
      actions={
        <>
          {meta ? <Badge tone={meta.tone}>{meta.label}</Badge> : null}
          <Button
            variant="secondary"
            leftIcon={<RefreshCw className="size-4" />}
            disabled={healthCheck.loading || healthCheck.checking}
            onClick={() => void healthCheck.refresh()}
          >
            刷新结果
          </Button>
        </>
      }
    >
      {/* 需求 2026120100121120499：「健康检查」升级为「智能进化」的常驻迁移通告，下线前不可关闭。 */}
      <section
        role="status"
        className="mb-4 flex items-start gap-3 rounded-xl border border-primary/30 bg-primary/5 px-4 py-3"
      >
        <Info className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden />
        <p className="m-0 text-sm leading-6 text-foreground">
          「健康检查」已升级为
          <a
            className="mx-0.5 font-medium text-primary underline underline-offset-2 hover:text-primary/80"
            href="/evolution-factory"
            onClick={(e) => {
              e.preventDefault();
              history.push('/evolution-factory');
            }}
          >
            「智能进化」
          </a>
          ，原「健康检查」功能将于 12 月 10 日下线，如有特殊需求，请联系平台方沟通。
        </p>
      </section>
      {healthCheck.loading && !healthCheck.summary ? (
        <div className="flex flex-col items-center justify-center py-20">
          <Spin tip="正在加载健康检查结果" />
        </div>
      ) : healthCheck.error ? (
        <section className="rounded-xl border border-border/60 bg-card">
          <Empty
            title="健康检查结果加载失败"
            description={healthCheck.error}
            action={
              <Button variant="secondary" onClick={() => void healthCheck.refresh()}>
                重试
              </Button>
            }
          />
        </section>
      ) : !healthCheck.summary ? (
        <section className="rounded-xl border border-border/60 bg-card">
          <Empty
            title="暂无健康检查结果"
            description="可以点击重新检测，结果生成后刷新查看。"
            action={<Button onClick={() => void healthCheck.runDiagnose()}>重新检测</Button>}
          />
        </section>
      ) : (
        // 体检报告宽度收窄居中（设计延展 §4）：HealthCheckView 自带 Card，不做双层白卡。
        <div className="mx-auto w-full max-w-[1200px]">
          <HealthCheckView
            summary={healthCheck.summary}
            capability={healthCheck.capability}
            botName={bot.name}
            loading={healthCheck.loading}
            checking={healthCheck.checking}
            onReDiagnose={healthCheck.runDiagnose}
            onApplyPatch={healthCheck.openPatchFix}
            onViewPatchHistory={healthCheck.openPatchFix}
            applyingPatch={healthCheck.applying}
          />
        </div>
      )}

      <PatchPreviewModal
        request={healthCheck.patchFix}
        draftNotice={healthCheck.draftNotice}
        loading={healthCheck.previewLoading}
        applying={healthCheck.applying}
        onConfirm={healthCheck.confirmPatchFix}
        onOpenChange={(open) => !open && healthCheck.closePatchFix()}
      />
    </BotSubpageShell>
  );
};

export default BotHealthCheckPage;