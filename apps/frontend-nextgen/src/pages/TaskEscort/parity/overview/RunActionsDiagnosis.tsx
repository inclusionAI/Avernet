import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { Textarea } from '@/components/ui/Textarea';
import type { RunActionsState } from '@/hooks/taskEscortParity/useRunActions';
import type { useRunActionResources } from '@/hooks/taskEscortParity/useRunActionResources';
import { useRunActionDiagnosis } from '@/hooks/taskEscortParity/useRunActionDiagnosis';
import { useState } from 'react';
import { Button, ReadFeedback } from './OverviewShared';

type Resources = ReturnType<typeof useRunActionResources>;
export function RunActionsDiagnosis({ context, actions, resources }: { context: TaskEscortParityContext; actions: RunActionsState; resources: Resources }) {
  const [customPrompt, setCustomPrompt] = useState('');
  const diagnosis = useRunActionDiagnosis(resources.scope, actions.attempt?.diagnosis?.diagnosisId);
  const result = diagnosis.data?.result;
  const [reviewed, setReviewed] = useState<string | null>(null);
  const candidate = diagnosis.data?.status === 'completed' && result?.fixedYaml ? JSON.stringify([actions.attempt?.diagnosis?.diagnosisId, result.fixedYaml, result.diff]) : null;
  const canOpenEditor = !!candidate && reviewed === candidate && !diagnosis.loading && !diagnosis.error && !actions.pending && resources.capabilities.data?.canView === true && !resources.capabilities.loading && !resources.capabilities.error;
  const canDiagnose = resources.capabilities.data?.canView === true && resources.capabilities.data.canDiagnose === true;
  return (
    <div className="space-y-4">
      <p className="rounded-lg border border-border bg-muted p-3 text-xs text-muted-foreground">仅生成诊断和修复建议供审阅，不会自动保存、部署或执行工作流。关闭面板只停止状态读取，不会取消服务端已受理的诊断。</p>
      <Textarea aria-label="补充诊断要求" value={customPrompt} onChange={(event) => setCustomPrompt(event.target.value)} maxLength={2000} placeholder="可选：补充需要检查的问题" disabled={actions.pending || !!actions.attempt?.locked} />
      {!canDiagnose && resources.capabilities.data && <p className="text-xs text-muted-foreground">{resources.capabilities.data.reasons.diagnose || '当前宿主或会话不支持自动修复诊断。'}</p>}
      <Button disabled={!canDiagnose || resources.capabilities.loading || !!resources.capabilities.error || actions.pending || !!actions.attempt?.locked} onClick={() => void actions.dispatch({ customPrompt: customPrompt.trim() || undefined })}>
        {actions.pending ? '提交诊断中…' : '确认发起修复诊断'}
      </Button>
      <ReadFeedback state={diagnosis} label="修复诊断" />
      {diagnosis.data && <p role="status" className="text-xs text-muted-foreground">诊断状态：{({ pending: '等待中', running: '诊断中', failed: '失败', completed: '诊断完成，待审阅' })[diagnosis.data.status]}</p>}
      {diagnosis.data?.error && <p role="alert" className="text-xs text-destructive">{diagnosis.data.error}</p>}
      {result && (
        <section aria-label="修复诊断审阅" className="space-y-4">
          <section><h3 className="text-sm font-medium">诊断摘要</h3><p className="mt-1 whitespace-pre-wrap break-words text-xs">{result.summary}</p></section>
          <section><h3 className="text-sm font-medium">错误链</h3>{result.errorChain.map((item, index) => <article key={`${item.nodeId}:${index}`} className="mt-2 space-y-1 rounded-lg border border-border p-3 text-xs"><p>{item.nodeTitle || item.nodeId}</p>{item.errorText && <p className="whitespace-pre-wrap break-words text-destructive">{item.errorText}</p>}<p className="whitespace-pre-wrap break-words text-muted-foreground">{item.analysis}</p></article>)}</section>
          <section><h3 className="text-sm font-medium">修复建议</h3>{result.fixSuggestions.map((item, index) => <article key={`${item.nodeId}:${item.field}:${index}`} className="mt-2 space-y-1 rounded-lg border border-border p-3 text-xs"><p>{item.nodeId} · {item.field}</p><p className="whitespace-pre-wrap break-words">{item.reason}</p><dl><dt>原值</dt><dd className="whitespace-pre-wrap break-words text-muted-foreground">{item.oldValue}</dd><dt>建议值</dt><dd className="whitespace-pre-wrap break-words text-muted-foreground">{item.newValue}</dd></dl></article>)}</section>
          <section><h3 className="text-sm font-medium">建议变更</h3>{result.diff.map((item, index) => <article key={`${item.path}:${index}`} className="mt-2 rounded-lg border border-border p-3 text-xs"><p className="break-all">{item.type} · {item.path}</p><pre className="tcov-evidence mt-2">{item.oldValue ? `原值：${item.oldValue}\n` : ''}{item.newValue ?? item.value ?? '移除'}</pre></article>)}</section>
          {result.fixedYaml && <details className="text-xs"><summary className="cursor-pointer">查看建议 YAML（仅供审阅）</summary><pre className="tcov-evidence mt-2">{result.fixedYaml}</pre></details>}
          <p className="text-xs text-muted-foreground">未保存或部署任何修复。候选进入编辑器后仍需重新核验、校验并应用草稿，保存与发布分别确认。</p>
          {candidate && <label className="flex items-start gap-2 text-xs"><input type="checkbox" checked={reviewed === candidate} onChange={(event) => setReviewed(event.target.checked ? candidate : null)} />我已审阅诊断及候选差异，继续到受控编辑器</label>}
          <Button variant="outline" disabled={!canOpenEditor} onClick={() => {
            const selection = actions.selection;
            const receipt = actions.attempt?.diagnosis;
            if (!canOpenEditor || !selection || !receipt) return;
            context.navigate('editor', { workflowId: context.workflowId, repairRunId: selection.run.id, repairDiagnosisId: receipt.diagnosisId });
          }}>在编辑器中审阅修复候选</Button>
        </section>
      )}
      {actions.attempt?.diagnosis && <Button variant="outline" size="sm" disabled={diagnosis.loading} onClick={diagnosis.refresh}>刷新诊断状态</Button>}
    </div>
  );
}
