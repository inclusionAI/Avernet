import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { Modal, ModalContent, ModalDescription, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Segmented } from '@/components/ui/Segmented';
import { Spin } from '@/components/ui/Spin';
import type { BotDomain } from '@/services/botWorkshop';
import {
  botContainerService,
  formatInstanceName,
  type ContainerInstance,
  type ContainerScaleApproval,
  type ContainerSnapshot,
} from '@/services/botWorkshop/botContainerService';
import React from 'react';
import { toast } from 'sonner';

import { ContainerInstanceList } from './ContainerInstanceList';
import { ContainerScalePanel } from './ContainerScalePanel';

export interface ContainerInstancesModalProps {
  bot?: BotDomain;
  /** 容器接口要求显式携带的当前用户 ID。 */
  userId?: string;
  canRestart?: boolean;
  onClose: () => void;
}

type ContainerTab = 'instances' | 'scale';

function isScaleEligible(bot?: BotDomain, userId?: string) {
  return Boolean(
    bot &&
      userId &&
      bot.runtime.engine !== 'teclaw' &&
      bot.deployment === 'cloud' &&
      bot.serviceMode === 'service' &&
      bot.lifecycle === 'running',
  );
}

export function ContainerInstancesModal({ bot, userId, canRestart = false, onClose }: ContainerInstancesModalProps) {
  const [snapshot, setSnapshot] = React.useState<ContainerSnapshot>();
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState('');
  const [restartingId, setRestartingId] = React.useState<string>();
  const [copiedId, setCopiedId] = React.useState<string>();
  const [tab, setTab] = React.useState<ContainerTab>('instances');
  const [delta, setDelta] = React.useState('');
  const [submittingScale, setSubmittingScale] = React.useState(false);
  const [scaleApproval, setScaleApproval] = React.useState<ContainerScaleApproval>();

  const canScale = isScaleEligible(bot, userId) && canRestart;
  const numericDelta = Number(delta);
  const atLeastOneInstance = snapshot ? snapshot.summary.total + numericDelta >= 1 : false;
  const deltaValid =
    delta.trim() !== '' &&
    Number.isInteger(numericDelta) &&
    numericDelta !== 0 &&
    atLeastOneInstance;
  const targetCount = snapshot ? snapshot.summary.total + (deltaValid ? numericDelta : 0) : undefined;
  const rawScaleApprovalUrl = scaleApproval?.approvalUrl;
  const scaleApprovalUrl =
    rawScaleApprovalUrl && /^https?:\/\//i.test(rawScaleApprovalUrl) ? rawScaleApprovalUrl : undefined;

  const load = React.useCallback(async () => {
    if (!bot || !userId || bot.runtime.engine === 'teclaw') return;
    setLoading(true);
    setError('');
    try {
      setSnapshot(await botContainerService.list(bot.id, userId, bot.ownerId));
    } catch (cause) {
      setSnapshot(undefined);
      setError(cause instanceof Error ? cause.message : '容器实例加载失败');
    } finally {
      setLoading(false);
    }
  }, [bot, userId]);

  React.useEffect(() => {
    if (bot) void load();
  }, [bot, load]);

  React.useEffect(() => {
    if (!canScale) setTab('instances');
  }, [canScale]);

  React.useEffect(() => {
    setScaleApproval(snapshot?.scaleApproval);
  }, [snapshot?.scaleApproval]);

  const restart = async (instance: ContainerInstance) => {
    if (!bot || !userId || bot.runtime.engine === 'teclaw' || instance.status !== 'abnormal' || !canRestart) return;
    setRestartingId(instance.id);
    try {
      await botContainerService.restart(bot.id, instance.id, userId);
      toast.success(`实例 ${formatInstanceName(instance.id)} 已开始重启`);
      await load();
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : '实例重启失败');
    } finally {
      setRestartingId(undefined);
    }
  };

  const submitScale = async () => {
    if (!bot || !userId || !canScale || !deltaValid) return;
    setSubmittingScale(true);
    try {
      const result = await botContainerService.scale(bot.id, numericDelta, userId, bot.ownerId);
      setScaleApproval(result.approval);
      setDelta('');
      toast.success('扩缩容审批已提交');
      await load();
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : '扩缩容审批提交失败');
    } finally {
      setSubmittingScale(false);
    }
  };

  const copyProviderId = async (instance: ContainerInstance) => {
    if (!instance.providerInstanceId || !navigator.clipboard) return;
    await navigator.clipboard.writeText(instance.providerInstanceId);
    setCopiedId(instance.id);
    window.setTimeout(() => setCopiedId((current) => (current === instance.id ? undefined : current)), 1500);
  };

  return (
    <Modal open={Boolean(bot)} onOpenChange={(open) => !open && onClose()}>
      <ModalContent size="xl" className="max-h-[85vh] p-0">
        <ModalHeader className="border-b border-divider px-6 py-5">
          <ModalTitle>容器实例 · {bot?.name}</ModalTitle>
          <ModalDescription>查看运行态服务 Bot 的实例健康状态；Owner 可重启异常实例并提交扩缩容审批。</ModalDescription>
        </ModalHeader>
        <div className="min-h-40 px-6 py-5">
          {bot && !userId ? <Spin tip="正在获取当前用户身份…" /> : null}
          {loading && !snapshot ? <Spin tip="正在加载容器实例…" /> : null}
          {error ? (
            <Empty
              title="容器实例加载失败"
              description={error}
              action={
                <Button variant="secondary" onClick={() => void load()}>
                  重试
                </Button>
              }
            />
          ) : null}
          {snapshot && canScale ? (
            <Segmented<ContainerTab>
              value={tab}
              options={[
                { value: 'instances', label: '实例列表' },
                { value: 'scale', label: '扩缩容' },
              ]}
              onChange={setTab}
              aria-label="容器实例视图"
              className="mb-4 w-fit"
            />
          ) : null}
          {snapshot
            ? tab === 'scale' && canScale
              ? (
                  <ContainerScalePanel
                    snapshot={snapshot}
                    delta={delta}
                    deltaValid={deltaValid}
                    targetCount={targetCount}
                    submittingScale={submittingScale}
                    scaleApproval={scaleApproval}
                    scaleApprovalUrl={scaleApprovalUrl}
                    onDeltaChange={setDelta}
                    onSubmit={() => void submitScale()}
                  />
                )
              : (
                  <ContainerInstanceList
                    snapshot={snapshot}
                    engineName={bot?.runtime.engine}
                    canRestart={canRestart}
                    restartingId={restartingId}
                    copiedId={copiedId}
                    onRestart={(instance) => void restart(instance)}
                    onCopy={(instance) => void copyProviderId(instance)}
                  />
                )
            : null}
        </div>
      </ModalContent>
    </Modal>
  );
}
