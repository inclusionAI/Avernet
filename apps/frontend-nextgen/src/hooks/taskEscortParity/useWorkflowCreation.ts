import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import type { WorkflowAuthoringSpec } from '@/domain/taskEscortParity/workflowAuthoringTypes';
import { workflowAuthoringService } from '@/services/taskEscortParity/workflowAuthoringService';
import { workflowCreationPermissionService } from '@/services/taskEscortParity/workflowCreationPermissionService';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useWorkflowCreationAi } from './useWorkflowCreationAi';
import { useWorkflowCreationBots } from './useWorkflowCreationBots';

export type WorkflowCreationSource = 'blank' | 'existing' | 'ai';
interface CreationForm {
  source: WorkflowCreationSource;
  workflowId: string;
  title: string;
  sourceWorkflowId: string;
  aiSourceWorkflowId: string;
  botOwnerId: string;
  botId: string;
}
const emptyForm: CreationForm = {
  source: 'blank',
  workflowId: '',
  title: '',
  sourceWorkflowId: '',
  aiSourceWorkflowId: '',
  botOwnerId: '',
  botId: '',
};

export function workflowCreationIdError(value: string): string | null {
  const id = value.trim();
  if (!id) return '请填写工作流 ID';
  if (/\s/.test(id)) return '工作流 ID 不能包含空格';
  if (
    !/^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/.test(id) ||
    id.includes('..') ||
    id.endsWith('.') ||
    id.endsWith('.lock') ||
    /^__.+__$/.test(id)
  )
    return '工作流 ID 需以字母、数字或下划线开头，只能包含字母、数字、下划线、点、连字符，不能使用保留格式或以 . / .lock 结尾';
  return null;
}
export function workflowCreationError(error: unknown): string {
  const status = error && typeof error === 'object' && 'status' in error ? error.status : undefined;
  if (status === 409) return '工作流 ID 已存在或源快照发生冲突（409），请检查 ID 或刷新来源后重试。';
  if (status === 403) return '当前身份没有创建或访问来源的权限（403），请检查权限后重试。';
  return error instanceof Error ? error.message : '创建工作流失败，请重试';
}

interface PendingGrant {
  workflowId: string;
  botOwnerId: string;
  botId: string;
  requesterUserId: string;
}
interface CreationState {
  token: object;
  form: CreationForm;
  error: string;
  busy: boolean;
  uncertain: boolean;
  pendingGrant: PendingGrant | null;
  completed: boolean;
}
const validGrantField = (value: string) => !!value.trim() && !/[\p{Cc}\p{Cf}\u2028\u2029*?]/u.test(value);

/** Creation and authorization share a request fence but have distinct retry semantics. */
export function useWorkflowCreation(
  context: TaskEscortParityContext,
  onCreated?: () => void,
  initialSource: WorkflowCreationSource = 'blank',
) {
  const allowed = (context.creationReady ?? context.ready) && !!context.userId?.trim() && !!context.spaceId?.trim();
  const token = useMemo(() => ({}), [context.scopeKey, context.userId, context.spaceId, allowed]);
  const latest = useRef(token);
  latest.current = token;
  const initial: CreationState = {
    token,
    form: { ...emptyForm, source: initialSource, botOwnerId: context.userId ?? '' },
    error: '',
    busy: false,
    uncertain: false,
    pendingGrant: null,
    completed: false,
  };
  const [state, setState] = useState(initial);
  const current = state.token === token ? state : initial;
  const { form } = current;
  // Retain the verified workflow and original grant target synchronously, even before React commits.
  const outcome = useRef({ token, pendingGrant: null as PendingGrant | null, uncertain: false, completed: false });
  if (outcome.current.token !== token)
    outcome.current = { token, pendingGrant: null, uncertain: false, completed: false };
  const request = useRef<{ token: object; controller: AbortController } | null>(null);
  useEffect(() => {
    latest.current = token;
    return () => {
      if (latest.current === token) latest.current = {};
      if (request.current?.token === token) {
        request.current.controller.abort();
        request.current = null;
      }
    };
  }, [token]);
  const bots = useWorkflowCreationBots(context);
  const ai = useWorkflowCreationAi(
    // Older AI readers fence scope/user; also bind them to the explicit space without parsing scopeKey.
    { ...context, scopeKey: JSON.stringify([context.scopeKey, context.spaceId]) },
    form.source === 'ai',
    form.workflowId.trim(),
    form.title.trim(),
    form.aiSourceWorkflowId,
  );
  const locked = () =>
    latest.current !== token || request.current?.token === token ||
    outcome.current.uncertain || !!outcome.current.pendingGrant || outcome.current.completed;
  const formLocked = current.busy || current.uncertain || !!current.pendingGrant || current.completed;
  const update = (patch: Partial<CreationForm>) => {
    if (locked()) return;
    setState({ ...initial, form: { ...form, ...patch } });
  };
  const idError = workflowCreationIdError(form.workflowId);
  const validFields = !idError && !!form.title.trim() && !/[\u0000-\u001f\u007f]/.test(form.title);
  const botSelectionInvalid = !!form.botId && !bots.options.some((bot) => bot.id === form.botId);
  const canSubmit = allowed && !current.uncertain && !current.completed && !current.busy && (
    !!current.pendingGrant || (
      validFields && !ai.busy && bots.ready && !bots.loading && !bots.error &&
      validGrantField(form.botOwnerId) && validGrantField(form.botId) && !botSelectionInvalid &&
      (form.source === 'blank' ||
        (form.source === 'existing' && !!form.sourceWorkflowId && form.sourceWorkflowId !== form.workflowId.trim()) ||
        (form.source === 'ai' && !!ai.appliedSpec))
    )
  );
  // A retained submit callback must not reuse stale catalog membership or an earlier form.
  const eligibility = useRef({ form, canSubmit });
  eligibility.current = { form, canSubmit };
  const submit = async (): Promise<void> => {
    if (
      latest.current !== token || request.current?.token === token || !allowed || !context.userId ||
      outcome.current.uncertain || outcome.current.completed ||
      (!outcome.current.pendingGrant && (!eligibility.current.canSubmit || eligibility.current.form !== form))
    ) return;
    const controller = new AbortController();
    const operation = { token, controller };
    request.current = operation;
    setState({ ...current, busy: true, error: '', pendingGrant: outcome.current.pendingGrant });
    const active = () => latest.current === token && request.current === operation && !controller.signal.aborted;
    const input = { workflowId: form.workflowId.trim(), title: form.title.trim() };
    const identity = { user_id: context.userId };
    try {
      let pendingGrant = outcome.current.pendingGrant;
      if (!pendingGrant) {
        let createdId: string;
        if (form.source === 'existing') {
          const result = await workflowAuthoringService.createFromExisting(
            { ...input, sourceWorkflowId: form.sourceWorkflowId }, identity, controller.signal,
          );
          createdId = result.targetWorkflowId;
        } else {
          const spec: WorkflowAuthoringSpec =
            form.source === 'ai' && ai.appliedSpec
              ? await workflowAuthoringService.createFromSpec(
                  { ...input, spec: ai.appliedSpec }, identity, controller.signal,
                )
              : await workflowAuthoringService.createBlank(input, identity, controller.signal);
          createdId = spec.id;
        }
        // A late create must never authorize a target from a departed scope/user/space.
        if (!active()) return;
        if (createdId !== input.workflowId) throw new Error('创建响应不属于目标工作流，请刷新后确认创建结果。');
        pendingGrant = {
          workflowId: createdId,
          botOwnerId: form.botOwnerId.trim(),
          botId: form.botId,
          requesterUserId: context.userId,
        };
        outcome.current.pendingGrant = pendingGrant;
        setState({ ...current, busy: true, error: '', pendingGrant });
      }
      await workflowCreationPermissionService.grant(
        pendingGrant.workflowId,
        { botOwnerId: pendingGrant.botOwnerId, botId: pendingGrant.botId },
        pendingGrant.requesterUserId,
        controller.signal,
      );
      if (!active()) return;
      outcome.current.completed = true;
      outcome.current.pendingGrant = null;
      setState({ ...current, busy: false, error: '', pendingGrant: null, completed: true });
      if (context.openCreatedWorkflow) context.openCreatedWorkflow(pendingGrant.workflowId);
      else {
        context.refreshWorkflows();
        context.navigate('editor', { workflowId: pendingGrant.workflowId });
      }
      onCreated?.();
    } catch (error) {
      if (active() && !outcome.current.completed) {
        const pendingGrant = outcome.current.pendingGrant;
        if (pendingGrant) {
          setState({
            ...current, busy: false, pendingGrant,
            error: '工作流已创建，授权未完成。请重试授权；如登录已失效或权限不足，请重新登录或联系管理员。',
          });
        } else {
          const status = error && typeof error === 'object' && 'status' in error ? error.status : undefined;
          const uncertain =
            !!(error && typeof error === 'object' && 'creationUncertain' in error && error.creationUncertain) ||
            typeof status !== 'number' || status >= 500 || status === 408;
          outcome.current.uncertain = uncertain;
          setState({ ...current, busy: false, uncertain, error: workflowCreationError(error) });
        }
      }
    } finally {
      if (request.current === operation) {
        request.current = null;
        if (latest.current === token && !controller.signal.aborted)
          setState((previous) => (previous.token === token ? { ...previous, busy: false } : previous));
      }
    }
  };
  return {
    form, update, submit, canSubmit, allowed, formLocked, bots, botSelectionInvalid,
    pendingGrant: current.pendingGrant,
    busy: current.busy,
    uncertain: current.uncertain,
    error: current.error,
    idError,
    ai: {
      ...ai,
      // UI disabling alone cannot fence callbacks retained before creation started.
      changePrompt: (value: string) => { if (!locked()) ai.changePrompt(value); },
      generate: async () => { if (!locked()) await ai.generate(); },
      apply: () => { if (!locked()) ai.apply(); },
      cancel: () => { if (!locked()) ai.cancel(); },
      source: { ...ai.source, refresh: () => { if (!locked()) ai.source.refresh(); } },
    },
  };
}
