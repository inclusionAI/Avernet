import { Button } from '@/components/ui/Button';
import { Badge, type BadgeTone } from '@/components/ui/Badge';
import { Skeleton } from '@/components/ui/Skeleton';
import { usePublishProgress } from '@/hooks/usePublishProgress';
import { botContainerService, type ContainerInstance } from '@/services/botWorkshop/botContainerService';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { Check, ChevronRight, Copy, RefreshCw } from 'lucide-react';
import { useCallback, useEffect, useState, type ReactNode } from 'react';

/** 分批进度仅对 online 发布且正在部署/运行的发布单展示。 */
export function isOnlineDeploying(item: {
  status: string;
  deployment?: { target?: string; status?: string } | null;
}): boolean {
  const deploying = item.status === 'deploying' || item.deployment?.status === 'running';
  const onlineTarget =
    item.deployment?.target === 'running' || item.deployment?.target === 'online';
  return deploying && onlineTarget;
}

const DEVICE_RESULT_LABEL: Record<string, string> = {
  PENDING: '待执行',
  PROCESSING: '执行中',
  SUCCESS: '发布成功',
  COMPLETED: '发布成功',
  FAILED: '失败',
  SKIPPED: '已跳过',
};

const BATCH_STATUS_LABEL: Record<string, string> = {
  PENDING: '待执行',
  RUNNING: '执行中',
  COMPLETED: '发布成功',
  SUCCESS: '发布成功',
  FAILED: '失败',
  ROLLED_BACK: '已回滚',
};

const DEVICE_RESULT_CLASS: Record<string, string> = {
  PENDING: 'border-border bg-muted/30 text-muted-foreground',
  PROCESSING: 'border-primary/40 bg-primary/10 text-primary',
  SUCCESS: 'border-success/40 bg-success/10 text-success',
  FAILED: 'border-destructive/40 bg-destructive/10 text-destructive',
  SKIPPED: 'border-border bg-muted/30 text-muted-foreground',
  default: 'border-warning/40 bg-warning/10 text-warning',
};

const PUBLISH_STATUS_TONE: Record<string, BadgeTone> = {
  PENDING: 'neutral',
  ACTIVE: 'primary',
  RUNNING: 'primary',
  APPROVING: 'warning',
  COMPLETED: 'success',
  SUCCESS: 'success',
  FAILED: 'error',
  REJECTED: 'error',
  REVOKED: 'error',
  ROLLED_BACK: 'neutral',
  SKIPPED: 'neutral',
};

const PUBLISH_STATUS_LABEL: Record<string, string> = {
  PENDING: '待发布',
  ACTIVE: '发布中',
  RUNNING: '发布中',
  APPROVING: '待确认',
  COMPLETED: '发布完成',
  SUCCESS: '发布完成',
  FAILED: '发布失败',
  REJECTED: '已驳回',
  REVOKED: '已撤销',
  ROLLED_BACK: '已回滚',
};

/** 失败实例行：实例标签 + 逐台原因文本 */
type FailureLine = { key: string; label: string; detail?: string };

/** lifecycle 单设备失败的展示文本：code：message（缺 message 只剩 code，反之只剩 message） */
const failureDeviceDetail = (device: { code?: string; message?: string }): string | undefined =>
  device.code
    ? `${device.code}${device.message ? `：${device.message}` : ''}`
    : device.message;

/** 失败实例块（progress 不可读、仅 lifecycle 有明细的场景同样渲染） */
const renderFailureBlock = (lines: FailureLine[]) =>
  lines.length > 0 ? (
    <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 text-destructive">
      <p className="m-0 text-sm font-medium">失败实例（{lines.length}）</p>
      <ul className="m-0 mt-1 list-inside list-disc text-xs">
        {lines.slice(0, 10).map((line, index) => (
          <li key={`${line.key || index}`} className="break-all">
            {line.label}
            {line.detail ? ` · ${line.detail}` : ''}
          </li>
        ))}
      </ul>
    </div>
  ) : null;

/**
 * Batched publish progress section. Polls BaaS progress for one publication
 * and renders the overall bar plus per-batch device tables. The only actions
 * are the optional terminal rollback slot and the manual-mode stage-gate
 * approval shown while BaaS reports APPROVING.
 */
export function PublishProgressSection({
  botId,
  ownerId,
  userId,
  publicationId,
  onProgress,
  rollbackSlot,
  progressPolling,
  onApprove,
  approvePending,
  refreshToken,
}: {
  botId?: string;
  ownerId?: string;
  userId?: string;
  publicationId: number;
  onProgress?: (progress: { timeline?: { gmt_create?: string; gmt_modified?: string }; status?: string } | undefined) => void;
  /** Action row rendered right after the publish-status badge. Surfaced for
   * SUCCESS (成功回滚/重新发布) and FAILED terminals (失败回滚/重试失败设备). */
  rollbackSlot?: ReactNode;
  /** 受限轮询门（service-bot-retry-failed-devices）：仅设备级重试受理后的「重试中」
   * 窗口由弹窗置真；其余场景缺省保持单次拉取 + 手动刷新的行为不变。 */
  progressPolling?: { active?: boolean; intervalMs?: number };
  /** Manual-mode action: approve the current BaaS stage gate. */
  onApprove?: () => void | Promise<void>;
  approvePending?: boolean;
  /** Bumped by the caller after an approval to re-pull progress. */
  refreshToken?: number;
}) {
  const { progress, loading, error, retry } = usePublishProgress(
    botId,
    publicationId,
    ownerId,
    Boolean(botId),
    progressPolling,
    refreshToken,
  );
  const [refreshing, setRefreshing] = useState(false);
  useEffect(() => {
    onProgress?.(progress);
  }, [progress, onProgress]);
  // 点击刷新后保留一个最小可见的转圈窗口(否则本地响应太快看不到反馈)。
  useEffect(() => {
    if (!refreshing) return;
    const timer = setTimeout(() => setRefreshing(false), 600);
    return () => clearTimeout(timer);
  }, [refreshing]);
  // 关联容器实例:progress 的 device_uuid 与容器实例 id 同源(均为 BaaS device uuid),
  // 用容器实例的 providerInstanceId/id 作为实例名,与「容器实例」页展示一致。
  const [instanceByName, setInstanceByName] = useState<Record<string, ContainerInstance>>({});
  // lifecycle 的 deployment.failure.devices（2026-12-15）：失败实例错误信息的唯一数据源——
  // progress.failed_devices 的 result_message 是原始 stdout/stderr 大 JSON,不再作为错误信息
  // 展示（2026-12-15 拍板：实例错误只展示 lifecycle 逐台 code+message）。弹窗打开即拉
  // （不看 progress 状态）:陈年失败单（lifecycle status 仍为 deploying 的 internal failed）
  // BaaS workflow 常不可读,progress 409/无数据时 lifecycle 仍是失败明细唯一数据源——spec
  // 要求进度失败不清生命周期的失败信息。lifecycle 无设备级明细/拉取失败时静默不渲染。
  const [lifecycleFailureDevices, setLifecycleFailureDevices] = useState<
    { instanceId?: string; code?: string; message?: string }[] | undefined
  >();
  useEffect(() => {
    if (!botId || !publicationId) return;
    let active = true;
    botEditorService
      .listLifecycle(botId, ownerId, { suppressErrorNotification: true })
      .then((items) => {
        if (!active) return;
        const current = items.find((item) => String(item.publicationId) === String(publicationId));
        setLifecycleFailureDevices(current?.deployment?.failure?.devices);
      })
      .catch(() => {
        // 拉取失败不阻塞展示:留空走 progress.failed_devices 降级,不报错打扰。
        if (active) setLifecycleFailureDevices(undefined);
      });
    return () => {
      active = false;
    };
  }, [botId, ownerId, publicationId]);
  const [copiedKey, setCopiedKey] = useState<string>();
  const copyValue = useCallback(async (key: string, value: string) => {
    if (!value || !navigator.clipboard) return;
    await navigator.clipboard.writeText(value);
    setCopiedKey(key);
    window.setTimeout(() => setCopiedKey((current) => (current === key ? undefined : current)), 1500);
  }, []);
  const [containersLoading, setContainersLoading] = useState(Boolean(botId && userId));
  const loadContainers = useCallback(() => {
    if (!botId || !userId) return;
    let active = true;
    setContainersLoading(true);
    botContainerService
      .list(botId, userId, ownerId, { suppressErrorNotification: true })
      .then((snapshot) => {
        if (!active) return;
        const map: Record<string, ContainerInstance> = {};
        for (const instance of snapshot.instances) {
          if (instance.id) map[instance.id] = instance;
          if (instance.providerInstanceId) map[instance.providerInstanceId] = instance;
        }
        setInstanceByName(map);
        setContainersLoading(false);
      })
      .catch(() => {
        // 容器实例加载失败不阻塞发布进度展示,降级用 device_uuid。
        if (active) setContainersLoading(false);
      });
    return () => {
      active = false;
    };
  }, [botId, userId, ownerId]);
  useEffect(() => {
    const cleanup = loadContainers();
    return cleanup;
  }, [loadContainers]);
  const instanceLabel = (device: { device_uuid?: string; device_id?: string | number }): string => {
    const key = device.device_uuid ?? String(device.device_id ?? '');
    const instance = key ? instanceByName[key] : undefined;
    return instance?.providerInstanceId || instance?.id || device.device_uuid || (device.device_id !== null && device.device_id !== undefined ? String(device.device_id) : '—');
  };
  if (loading && !progress) {
    return <p className="m-0 text-xs text-[var(--color-muted)]">加载分批进度…</p>;
  }
  // 进度不可读（409 发布单创建中/网络错误）：lifecycle 的失败明细是唯一展示面,
  // spec 要求不得因进度失败清空失败信息（specs/service-bot-publish-ticket-modal）。
  const lifecycleFailureLines = (lifecycleFailureDevices ?? []).map((device) => ({
    key: device.instanceId ?? '',
    label: instanceLabel({ device_uuid: device.instanceId }),
    detail: failureDeviceDetail(device),
  }));
  if (error && !progress) {
    return (
      <div>
        <p className="m-0 text-xs text-destructive">{error}</p>
        {renderFailureBlock(lifecycleFailureLines)}
      </div>
    );
  }
  if (!progress) return null;
  const batches = progress.device_details ?? [];
  // 自定义进度:以批次完成率为准(全部批次 COMPLETED/SUCCESS 才 100%),
  // 实例计数用实际终态成功/跳过数(不含 PROCESSING),避免"100% 但实例执行中"。
  const allDevices = batches.flatMap((b) => b.devices);
  const totalDevices = allDevices.length || progress.overall_progress.total_devices;
  const successDevices = allDevices.filter((d) => d.result_status === 'SUCCESS').length;
  const failedDevices = allDevices.filter((d) => d.result_status === 'FAILED').length;
  const completedBatches = batches.filter((b) => b.status === 'COMPLETED' || b.status === 'SUCCESS').length;
  const totalBatches = batches.length || progress.overall_progress.total_batches;
  const customPct = totalBatches > 0 ? Math.min(100, (completedBatches / totalBatches) * 100) : 0;
  // 失败实例列表（2026-12-15 拍板）：lifecycle deployment.failure.devices 单一数据源（逐台
  // code+message，如 HOOK_FAILED：The instance startup hook failed.）；progress.failed_devices
  // 的 result_message（原始 stdout/stderr JSON）不再展示。
  const failureLines: { key: string; label: string; detail?: string }[] = lifecycleFailureLines;
  // 批次表实例行的错误文本同源：按 device_uuid 匹配 lifecycle 逐台明细,无匹配不渲染错误文本。
  const lifecycleErrorByUuid = new Map<string, string | undefined>();
  for (const device of lifecycleFailureDevices ?? []) {
    if (device.instanceId) lifecycleErrorByUuid.set(device.instanceId, failureDeviceDetail(device));
  }
  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <div className="flex items-center justify-between">
          <span className="flex items-center gap-1.5 text-sm font-medium">
            发布状态
            <RefreshCw
              className={`size-3.5 cursor-pointer text-muted-foreground outline-none hover:text-foreground ${loading || refreshing ? 'animate-spin' : ''}`}
              aria-label="刷新发布进度"
              role="button"
              tabIndex={0}
              onClick={(e) => {
                setRefreshing(true);
                retry();
                loadContainers();
                (e.currentTarget as SVGElement).blur();
              }}
            />
          </span>
          <span className="flex items-center gap-2">
            <Badge
              tone={PUBLISH_STATUS_TONE[progress.status] ?? 'neutral'}
              className="min-w-[64px] justify-center"
            >
              {customPct >= 100 && !['SUCCESS', 'COMPLETED', 'FAILED', 'REJECTED', 'REVOKED'].includes(progress.status)
                ? '即将完成'
                : PUBLISH_STATUS_LABEL[progress.status] ?? progress.status}
            </Badge>
            {progress.status === 'APPROVING' &&
            progress.publish_mode === 'manual' &&
            onApprove ? (
              <Button
                size="sm"
                variant="primary"
                disabled={approvePending}
                onClick={() => void onApprove()}
              >
                {approvePending ? '推进中…' : '确认推进下一批'}
              </Button>
            ) : null}
            {/* 插槽门控含 FAILED 终态（service-bot-retry-failed-devices）：重试失败设备
                与失败回滚都以 FAILED 为宿主态；SUCCESS 维持原有成功回滚/重新发布。 */}
            {(progress.status === 'SUCCESS' || progress.status === 'FAILED') && rollbackSlot ? rollbackSlot : null}
          </span>
        </div>
        <div className="flex justify-between text-xs text-[var(--color-muted)]">
          <span>
            批次 {completedBatches}/{totalBatches} · 实例 {successDevices}/
            {totalDevices}
            {failedDevices > 0 ? ` · 失败 ${failedDevices}` : ''}
          </span>
          <span>{Math.round(customPct)}%</span>
        </div>
        <progress className="h-2 w-full" max={100} value={customPct} aria-label="发布进度" />
      </div>
      {renderFailureBlock(failureLines)}
      {batches.length > 0 ? (
        <div className="space-y-4">
          {batches.map((batch) => (
            <details key={String(batch.batch_id)} className="rounded-lg border border-border">
              <summary className="flex cursor-pointer list-none items-center justify-between px-4 py-3 text-sm hover:bg-muted/40">
                <span className="flex items-center gap-1.5 font-medium">
                  <ChevronRight className="size-4 text-muted-foreground transition-transform [details[open]_&]:rotate-90" />
                  第 {batch.batch_index + 1} 批 · 共 {batch.devices.length} 个实例
                </span>
                <Badge tone={PUBLISH_STATUS_TONE[batch.status] ?? 'neutral'}>{BATCH_STATUS_LABEL[batch.status] ?? batch.status}</Badge>
              </summary>
              <div className="space-y-2 px-4 pb-4">
              <div className="overflow-hidden rounded-lg border border-border">
                <div className="grid grid-cols-[minmax(0,1fr)_minmax(88px,100px)_96px] gap-x-4 gap-y-0 border-b border-divider bg-muted/30 px-4 py-2 text-xs font-medium text-muted-foreground">
                  <span>实例名称</span>
                  <span>时间</span>
                  <span className="justify-self-center text-center">结果</span>
                </div>
                {batch.devices.map((device, index) => {
                  const instance = instanceByName[device.device_uuid ?? ''];
                  // 失败原因文本只取 lifecycle 逐台 code：message（2026-12-15 拍板），不透传
                  // progress 的 result_message 原始 JSON。
                  const lifecycleError = lifecycleErrorByUuid.get(device.device_uuid ?? '') ?? undefined;
                  return (
                    <div
                      key={`${device.device_uuid ?? index}`}
                      className="grid grid-cols-[minmax(0,1fr)_minmax(88px,100px)_96px] items-center gap-x-4 gap-y-0 border-b border-divider px-4 py-3 last:border-b-0"
                    >
                      <div className="min-w-0 flex-1">
                        {containersLoading ? (
                          <Skeleton.Line className="h-4 w-3/4" />
                        ) : (
                          <p className="break-all text-sm font-medium">{instanceLabel(device)}</p>
                        )}
                        {(() => {
                          if (containersLoading) return null;
                          if (!instance) {
                            return device.result_status === 'FAILED' && lifecycleError ? (
                              <p className="mt-1 break-all text-xs text-destructive">{lifecycleError}</p>
                            ) : null;
                          }
                          return (
                            <div className="mt-1 space-y-0.5 font-mono text-xs text-muted-foreground">
                              <div className="flex min-w-0 items-center gap-1">
                                <p className="m-0 break-all">ID: {instance.id}</p>
                                {instance.id ? (
                                  <Button
                                    variant="ghost"
                                    size="icon"
                                    className="size-5 shrink-0"
                                    aria-label={`复制 ${instance.id}`}
                                    leftIcon={copiedKey === `id-${instance.id}` ? <Check className="size-3 text-success" /> : <Copy className="size-3" />}
                                    onClick={() => void copyValue(`id-${instance.id}`, instance.id)}
                                  />
                                ) : null}
                              </div>
                              {instance.providerInstanceId ? (
                                <div className="flex min-w-0 items-center gap-1">
                                  <p className="m-0 break-all">Device ID: {instance.providerInstanceId}</p>
                                  <Button
                                    variant="ghost"
                                    size="icon"
                                    className="size-5 shrink-0"
                                    aria-label={`复制 ${instance.providerInstanceId}`}
                                    leftIcon={copiedKey === `pid-${instance.providerInstanceId}` ? <Check className="size-3 text-success" /> : <Copy className="size-3" />}
                                    onClick={() => void copyValue(`pid-${instance.providerInstanceId}`, instance.providerInstanceId!)}
                                  />
                                </div>
                              ) : null}
                              {device.result_status === 'FAILED' && lifecycleError ? (
                                <p className="m-0 break-all text-destructive">{lifecycleError}</p>
                              ) : null}
                            </div>
                          );
                        })()}
                      </div>
                      <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
                        {device.gmt_create
                          ? new Date(device.gmt_create).toLocaleString('zh-CN', { hour12: false })
                          : '—'}
                      </span>
                      <span
                        className={`justify-self-end rounded-full border px-2 py-0.5 text-xs font-medium ${DEVICE_RESULT_CLASS[device.result_status] ?? DEVICE_RESULT_CLASS.default}`}
                      >
                        {DEVICE_RESULT_LABEL[device.result_status] ?? device.result_status}
                      </span>
                    </div>
                  );
                })}
              </div>
              </div>
            </details>
          ))}
        </div>
      ) : null}
    </div>
  );
}
