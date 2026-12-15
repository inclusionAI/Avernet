import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import type { PublishFailure, ServicePublication } from '@/domain/botEditor';
import { AlertTriangle } from 'lucide-react';
import { describePublishFailure, resolvePublicationFailure } from './publishFailure';

function DetailItem({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="rounded-lg border border-border bg-muted/30 px-3 py-2">
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd className={`mt-0.5 break-all text-xs text-foreground ${mono ? 'font-mono' : ''}`}>{value || '-'}</dd>
    </div>
  );
}

/** 状态菜单内的失败原因摘要；点击「查看失败详情」由外层菜单打开详情弹窗。 */
export function PublishFailureNotice({
  publication,
  onOpenDetail,
}: {
  publication: ServicePublication;
  onOpenDetail: (failure: PublishFailure, publication: ServicePublication) => void;
}) {
  const failure = resolvePublicationFailure(publication);
  if (!failure) {
    if (publication.internalStatus !== 'failed' && publication.deployment?.status !== 'failed') return null;
    return (
      <p className="m-0 px-2 py-1 text-[11px] leading-5 text-muted-foreground">
        发布失败，暂无可展示的当前失败摘要，请重试或查看发布单。
      </p>
    );
  }
  const view = describePublishFailure(failure);
  return (
    <div className="px-2 py-1">
      <p className="m-0 flex items-start gap-1 text-xs font-medium text-destructive">
        <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
        <span>{view.title}</span>
      </p>
      <p className="m-0 mt-0.5 text-[11px] leading-5 text-muted-foreground">{view.suggestion}</p>
      <div className="mt-1 flex flex-wrap items-center gap-1.5">
        <Badge tone="error">{view.code}</Badge>
        <span className="text-[11px] text-muted-foreground">
          {view.stepLabel} · {view.stageLabel}
        </span>
        <Button
          variant="link"
          size="sm"
          className="h-auto px-0 text-[11px]"
          onClick={() => onOpenDetail(failure, publication)}
        >
          查看失败详情
        </Button>
      </div>
    </div>
  );
}

/** 发布失败详情弹窗：摘要、建议操作、技术字段与实例明细。 */
export function PublishFailureDetailModal({
  open,
  onOpenChange,
  botName,
  publication,
  failure,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  botName?: string;
  publication?: ServicePublication;
  failure: PublishFailure | null;
}) {
  const view = failure ? describePublishFailure(failure) : null;
  return (
    <Modal open={open} onOpenChange={onOpenChange}>
      <ModalContent size="lg">
        <ModalHeader>
          <ModalTitle className="flex items-center gap-2">
            <AlertTriangle className="size-4 text-destructive" aria-hidden />
            Bot 发布失败原因
          </ModalTitle>
          <ModalDescription>
            {botName || '当前 Bot'}
            {publication ? ` · V${publication.version}` : ''}
          </ModalDescription>
        </ModalHeader>

        {view ? (
          <div className="space-y-4">
            <div className="rounded-xl border border-destructive/20 bg-destructive/5 p-4">
              <p className="m-0 text-sm font-medium text-destructive">{view.title}</p>
              <p className="m-0 mt-1 text-xs leading-5 text-muted-foreground">{view.suggestion}</p>
              <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
                <Badge tone="error">{view.code}</Badge>
                <span>阶段：{view.stepLabel}</span>
                <span>环境：{view.stageLabel}</span>
                <span>操作：{view.actionLabel}</span>
                <span>时间：{view.occurredAtLabel}</span>
              </div>
            </div>

            <dl className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <DetailItem label="错误码" value={view.code} mono />
              <DetailItem label="失败实例数" value={String(view.failedCount)} />
              <DetailItem label="工作流 ID" value={view.workflowId} mono />
              <DetailItem label="操作 ID" value={view.operationId} mono />
            </dl>

            <p className="m-0 rounded-lg bg-muted/40 px-3 py-2 text-xs leading-5 text-muted-foreground">
              {view.safeMessage}
            </p>

            {view.devices.length > 0 ? (
              <div>
                <h4 className="mb-2 text-xs font-medium text-foreground">实例明细</h4>
                <div className="overflow-x-auto rounded-lg border border-border">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-muted/40 text-muted-foreground">
                      <tr>
                        <th className="px-3 py-2 font-medium">实例</th>
                        <th className="px-3 py-2 font-medium">失败原因</th>
                        <th className="px-3 py-2 font-medium">执行结果</th>
                        <th className="px-3 py-2 font-medium">退出码</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                      {view.devices.map((device, index) => (
                        <tr key={`${device.instanceId}-${index}`}>
                          <td className="px-3 py-2 font-mono text-muted-foreground">{device.instanceId}</td>
                          <td className="px-3 py-2 text-foreground">
                            <span className="block">{device.title}</span>
                            <span className="mt-0.5 block font-mono text-[10px] text-muted-foreground">
                              {device.code}
                            </span>
                          </td>
                          <td className="px-3 py-2 text-muted-foreground">{device.executionLabel}</td>
                          <td className="px-3 py-2 text-muted-foreground">{device.exitCode}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            ) : null}
          </div>
        ) : (
          <p className="m-0 rounded-xl border border-warning/20 bg-warning/5 p-4 text-xs leading-5 text-muted-foreground">
            本次发布没有可展示的当前失败摘要（可能为历史发布记录，或失败快照属于其他阶段/工作流，已过期）。请先重试；若仍失败，请联系管理员排查。
          </p>
        )}

        <ModalFooter>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            关闭
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
