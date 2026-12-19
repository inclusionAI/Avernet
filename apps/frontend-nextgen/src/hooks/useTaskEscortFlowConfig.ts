import type { TaskEscortWorkflowItem, TaskEscortWorkflowSpec } from '@/components/BotWorkshop/TaskEscort/types';
import type { CreateWorkflowFromYamlInput, WorkflowImportErrorField } from '@/services/taskEscort';
import { taskEscortService, WorkflowImportValidationError } from '@/services/taskEscort';
import { useCallback } from 'react';
import { useTaskEscortFlowScope } from './useTaskEscortFlowScope';

export interface UseTaskEscortFlowConfigOptions {
  botOwnerId?: string;
  /** Persisted Bot owner for executable-workflow discovery, not the legacy save/create scope. */
  bindingOwnerId?: string;
  botId?: string;
  enabled: boolean;
  editable: boolean;
}

export interface UseTaskEscortFlowConfigReturn {
  generation: number;
  workflows: TaskEscortWorkflowItem[];
  selectedWorkflowId: string | null;
  spec: TaskEscortWorkflowSpec | null;
  isLoadingList: boolean;
  isLoadingSpec: boolean;
  isCreatingWorkflow: boolean;
  isSaving: boolean;
  error: string | null;
  selectWorkflow: (workflowId: string) => void;
  refreshList: () => Promise<void>;
  createWorkflowFromYaml: (
    input: Pick<CreateWorkflowFromYamlInput, 'yaml' | 'command' | 'remark'>,
  ) => Promise<{ ok: true } | { ok: false; field: WorkflowImportErrorField; message: string }>;
  updateSpec: (spec: TaskEscortWorkflowSpec) => void;
  saveSpec: () => Promise<{ ok: true } | { ok: false; message: string }>;
}

export function useTaskEscortFlowConfig({
  botOwnerId,
  bindingOwnerId,
  botId,
  enabled,
  editable,
}: UseTaskEscortFlowConfigOptions): UseTaskEscortFlowConfigReturn {
  const { active, session, view, scopeError, loadList, publish, refreshList, selectWorkflow } = useTaskEscortFlowScope(
    botId,
    bindingOwnerId,
    enabled,
    JSON.stringify([botOwnerId, editable]),
  );
  const selectionToken = view.selection?.token;

  const createWorkflowFromYaml = useCallback(
    async (input: Pick<CreateWorkflowFromYamlInput, 'yaml' | 'command' | 'remark'>) => {
      const request = session?.request;
      if (
        !editable ||
        !session ||
        active.current !== session ||
        !request ||
        !session.view.workflows ||
        session.view.selection?.saving ||
        session.view.selection?.loading ||
        session.view.isCreatingWorkflow
      ) {
        return { ok: false, field: 'yaml', message: '请在可执行工作流列表加载完成后重试' } as const;
      }
      publish(session, { isCreatingWorkflow: true, error: null });
      try {
        const created = await taskEscortService.createWorkflowFromYaml(
          { ...input, botOwnerId, botId },
          session.view.workflows,
          request.signal,
        );
        if (active.current === session) {
          await loadList(session, created as TaskEscortWorkflowSpec);
        }
        return { ok: true } as const;
      } catch (cause: unknown) {
        if (cause instanceof WorkflowImportValidationError) {
          return { ok: false, field: cause.field, message: cause.message } as const;
        }
        const message = cause instanceof Error ? cause.message : '创建工作流失败';
        if (active.current === session && session.request === request) publish(session, { error: message });
        return { ok: false, field: 'yaml', message } as const;
      } finally {
        if (active.current === session) publish(session, { isCreatingWorkflow: false });
      }
    },
    [botId, botOwnerId, editable, loadList, publish, session],
  );

  const updateSpec = useCallback(
    (spec: TaskEscortWorkflowSpec) => {
      if (!editable || !session || active.current !== session) return;
      const selection = session.view.selection;
      if (!selection?.spec || selection.token !== selectionToken || selection.workflowId !== spec.id) return;
      publish(session, { selection: { ...selection, spec, dirty: true } });
    },
    [editable, publish, selectionToken, session],
  );

  const saveSpec = useCallback(async () => {
    const selection = session?.view.selection;
    if (
      !editable ||
      !session ||
      active.current !== session ||
      !selection?.spec ||
      selection.token !== selectionToken ||
      session.view.isCreatingWorkflow ||
      selection.saving
    ) {
      return { ok: false, message: '没有可保存的工作流' } as const;
    }
    const { workflowId, spec, token } = selection;
    publish(session, { selection: { ...selection, saving: true }, error: null });
    try {
      await taskEscortService.saveWorkflowSpec(
        workflowId,
        spec as unknown as Parameters<typeof taskEscortService.saveWorkflow>[0]['spec'],
        botOwnerId,
        botId,
      );
      const current = session.view.selection;
      if (current?.token === token && current.spec === spec) {
        publish(session, { selection: { ...current, dirty: false } });
      }
      return { ok: true } as const;
    } catch (cause: unknown) {
      const message = cause instanceof Error ? cause.message : '保存工作流失败';
      if (active.current === session && session.view.selection?.token === token) publish(session, { error: message });
      return { ok: false, message } as const;
    } finally {
      const current = session.view.selection;
      if (active.current === session && current?.token === token) {
        publish(session, { selection: { ...current, saving: false } });
      }
    }
  }, [botId, botOwnerId, editable, publish, selectionToken, session]);

  return {
    generation: session?.generation ?? 0,
    workflows: view.workflows ?? [],
    selectedWorkflowId: view.selection?.workflowId ?? null,
    spec: view.selection?.spec ?? null,
    isLoadingList: view.isLoadingList || (enabled && !scopeError && !session),
    isLoadingSpec: view.selection?.loading ?? false,
    isCreatingWorkflow: view.isCreatingWorkflow,
    isSaving: view.selection?.saving ?? false,
    error: scopeError ?? view.error,
    selectWorkflow,
    refreshList,
    createWorkflowFromYaml,
    updateSpec,
    saveSpec,
  };
}
