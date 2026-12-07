import { Button } from '@/components/ui/Button';
import { Checkbox } from '@/components/ui/Checkbox';
import type { EditorSpec } from '@/domain/taskEscortParity/editorTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { assertEditorDraft, editorIssueText, type EditorAuthoring } from '@/hooks/taskEscortParity/useEditorAuthoring';
import { useRunActionDiagnosis } from '@/hooks/taskEscortParity/useRunActionDiagnosis';
import { silenceRunActionError } from '@/hooks/taskEscortParity/useRunActions';
import { workflowAuthoringService } from '@/services/taskEscortParity/workflowAuthoringService';
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { EditorCode, StateView } from './EditorPrimitives';

type Authoring = Pick<EditorAuthoring, 'yaml' | 'replaceDraft'>;
interface Props {
  context: TaskEscortParityContext;
  original: EditorSpec;
  authoring: Authoring;
  canEdit: boolean;
  blocked: boolean;
}

/** A URL carries receipt IDs, never executable YAML. Re-read and validate before a local-only application. */
function RepairCandidate({ context, original, authoring, canEdit, blocked }: Props) {
  const scope = useMemo(() => ({ userId: context.userId!, workflowId: context.workflowId, runId: context.query.repairRunId! }),
    [context.userId, context.workflowId, context.query.repairRunId]);
  const diagnosis = useRunActionDiagnosis(scope, canEdit && context.ready ? context.query.repairDiagnosisId : undefined);
  const yaml = diagnosis.data?.status === 'completed' ? diagnosis.data.result?.fixedYaml : undefined;
  const [validation, setValidation] = useState<{ yaml: string; baseline: string; spec: EditorSpec; warnings: string[] } | null>(null);
  const [reviewed, setReviewed] = useState(false);
  const [validating, setValidating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [applied, setApplied] = useState(false);
  const active = useRef<AbortController | null>(null);
  const current = useRef({ yaml, baseline: authoring.yaml, canEdit, blocked });
  current.current = { yaml, baseline: authoring.yaml, canEdit, blocked };
  const reviewId = useId();
  useEffect(() => () => { active.current?.abort(); active.current = null; }, []);
  useEffect(() => {
    if (!canEdit) { active.current?.abort(); active.current = null; setValidating(false); setValidation(null); setReviewed(false); }
  }, [canEdit]);
  async function validate() {
    if (!yaml || active.current || !canEdit || blocked || !context.userId || !context.ready) return;
    const controller = new AbortController();
    active.current = controller;
    const baseline = authoring.yaml;
    setValidating(true);
    setValidation(null);
    setReviewed(false);
    setError(null);
    try {
      const result = await workflowAuthoringService.validateYaml(yaml, { user_id: context.userId }, controller.signal);
      if (controller.signal.aborted || active.current !== controller || !current.current.canEdit || current.current.blocked || current.current.yaml !== yaml || current.current.baseline !== baseline) return;
      if (!result.valid) throw new Error(editorIssueText(result.errors).join('；') || '修复候选校验未通过');
      const spec = assertEditorDraft(result.spec, original);
      setValidation({ yaml, baseline, spec, warnings: editorIssueText(result.warnings) });
    } catch (cause) {
      silenceRunActionError(cause);
      if (!controller.signal.aborted && active.current === controller) setError(cause instanceof Error ? cause.message : '修复候选校验失败');
    } finally {
      if (active.current === controller) { active.current = null; setValidating(false); }
    }
  }
  const valid = validation && validation.yaml === yaml && validation.baseline === authoring.yaml;
  const disabled = !canEdit || !context.ready || blocked || validating;
  return (
    <section aria-label="运行修复候选" className="space-y-3 rounded-lg border border-input bg-card p-4">
      <h3 className="m-0 text-sm font-semibold">运行修复候选 · 待人工应用</h3>
      <p className="text-xs text-muted-foreground">来源 Run {scope.runId}。此入口只读取诊断；不会重新诊断、保存、发布或执行工作流。</p>
      {!canEdit ? <p role="status" className="text-xs">当前身份没有工作流编辑权限，未读取或应用修复候选。</p> : <StateView loading={diagnosis.loading} error={diagnosis.error} retry={diagnosis.refresh} />}
      {diagnosis.data && !yaml && <p role="status" className="text-xs">{diagnosis.data.error || '诊断尚未提供可应用的完整修复 YAML。'}</p>}
      {yaml && <>
        <p className="whitespace-pre-wrap text-xs">{diagnosis.data?.result?.summary}</p>
        <details className="rounded-lg border border-input p-3 text-xs"><summary className="cursor-pointer">对照当前草稿与完整修复候选</summary>
          <EditorCode label="应用修复前的当前草稿" text={authoring.yaml} />
          <EditorCode label="完整修复候选 YAML" text={yaml} />
        </details>
        {!applied && <>
          <Button size="sm" variant="outline" disabled={disabled} onClick={() => void validate()}>{validating ? '校验修复候选中…' : '校验修复候选'}</Button>
          {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
          {validation && !valid && <p role="status" className="text-xs">当前草稿已更改，请重新校验并审阅。</p>}
          {valid && <>
            {validation.warnings.map((warning, index) => <p key={index} className="text-xs text-muted-foreground">{warning}</p>)}
            <label htmlFor={reviewId} className="flex items-start gap-2 text-xs"><Checkbox id={reviewId} checked={reviewed} disabled={disabled} onCheckedChange={setReviewed} />我已审阅完整候选，确认替换当前未保存的草稿</label>
          </>}
          <Button size="sm" disabled={disabled || !valid || !reviewed} onClick={() => {
            if (!valid || !reviewed || disabled) return;
            try { authoring.replaceDraft(validation.spec); setApplied(true); setError(null); }
            catch (cause) { setError(cause instanceof Error ? cause.message : '应用失败'); }
          }}>应用修复候选到当前草稿</Button>
        </>}
        {applied && <p role="status" className="text-xs text-success">修复候选已应用到画布和 YAML；尚未保存或发布。请使用编辑器原有保存与发布确认流程。</p>}
      </>}
    </section>
  );
}
export function EditorRunRepairCandidate(props: Props) {
  const { context } = props;
  if (!context.query.repairRunId || !context.query.repairDiagnosisId) return null;
  return <RepairCandidate key={JSON.stringify([context.scopeKey, context.userId, context.workflowId, context.ready, context.query.repairRunId, context.query.repairDiagnosisId])} {...props} />;
}
