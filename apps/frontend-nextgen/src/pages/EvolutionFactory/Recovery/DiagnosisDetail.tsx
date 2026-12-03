import { Button } from '@/components/ui/Button';
import { MarkdownReport } from '../OutputPrimitives';
import { recoveryTime } from '@/domain/recovery/presentation';
import { recoveryService } from '@/services/recovery/recoveryService';
import { useCallback } from 'react';
import { ErrorBox, useResource } from '../shared';
import { OriginalSessionLink, RecoveryBotCell } from './RecoveryBot';
export function DiagnosisDetail({ recordId, spaceId, onBack }: { recordId: string; spaceId: string; onBack(): void }) {
  const load = useCallback(() => recoveryService.record(recordId, spaceId), [recordId, spaceId]);
  const result = useResource(load);
  const item = result.data;
  return <section className="space-y-4" aria-label="诊断详情">
    <Button variant="ghost" size="sm" onClick={onBack}>返回记录列表</Button>
    <ErrorBox message={result.error} retry={result.reload} />
    {result.loading ? <p role="status">正在加载诊断…</p> : item && <>
      <h2 className="text-base font-semibold">诊断详情</h2>
      <RecoveryBotCell item={item} />
      <dl className="grid grid-cols-2 gap-3 text-sm">
        <div><dt className="text-muted-foreground">诊断结论</dt><dd>{item.conclusion}</dd></div>
        <div><dt className="text-muted-foreground">自愈状态</dt><dd>{item.status === 'not_needed' ? '无需自愈' : '未创建自愈'}</dd></div>
        <div><dt className="text-muted-foreground">诊断时间</dt><dd>{recoveryTime(item.diagnosedAtMs)}</dd></div>
        <div><dt className="text-muted-foreground">诊断编号</dt><dd className="break-all">{item.diagnosisId}</dd></div>
      </dl>
      <OriginalSessionLink botId={item.botId} ownerId={item.entityId} env={item.env} sessionKey={item.sessionKey || ''} />
      <section><h3 className="text-sm font-medium">业务诊断</h3><MarkdownReport content={item.businessDiagnosis || '未提供业务诊断。'} /></section>
      <section><h3 className="text-sm font-medium">系统诊断</h3><MarkdownReport content={item.systemDiagnosis || '未提供系统诊断。'} /></section>
    </>}
  </section>;
}
