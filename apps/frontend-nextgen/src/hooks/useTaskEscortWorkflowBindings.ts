/** Task Escort workflow binding hook: component state orchestration over the service layer. */
import {
  canUseBindingRelease,
  type WorkflowBindingConfig,
  type WorkflowBindingPermission,
  type WorkflowBindingReleases,
  type WorkflowBindingTarget,
} from '@/domain/taskEscortWorkflowBinding';
import { bindingErrorStatus, taskEscortWorkflowBindingService as api } from '@/services/taskEscortWorkflowBinding';
import { useCallback, useEffect, useRef, useState } from 'react';
import { createBindingRequestQueue } from '@/utils/taskEscortWorkflowBindingQueue';

type ReadState<T> = { kind: 'loading' } | { kind: 'ready'; value: T } | { kind: 'error'; message: string };

export interface WorkflowBindingState {
  permission: ReadState<WorkflowBindingPermission | null>;
  releases: ReadState<WorkflowBindingReleases> | { kind: 'not-requested' };
  saving?: boolean;
  saveError?: string;
}

export const loadingWorkflowBinding: WorkflowBindingState = {
  permission: { kind: 'loading' },
  releases: { kind: 'not-requested' },
};

export const addPermissionHint =
  '请让工作流编辑者在 ClawWeb → 工作流 → 管理 → 权限与版本中为此 Bot 和 Owner 添加精确记录，再刷新绑定。';
const editPermissionHint = '请联系工作流管理员在 ClawWeb → 工作流 → 管理 → 权限中确认你的编辑权限，再刷新绑定。';
const authHint = '缺少 ClawWeb 验证身份，请从支持 ClawWeb 登录的入口打开，再刷新绑定。';
const notFoundHint = '未找到工作流或绑定接口，请确认 ClawWeb 部署后刷新绑定。';

function authError(error: unknown): string | undefined {
  const status = bindingErrorStatus(error);
  if (status === 401) return authHint;
  if (status === 403) return editPermissionHint;
}

function saveErrorMessage(error: unknown): string {
  const status = bindingErrorStatus(error);
  if (status === 409) return '绑定已在别处更新，本次未保存。请刷新绑定，核对最新配置后再试。';
  if (status === 404) return '未找到工作流、绑定接口或原权限记录，请在 ClawWeb 核对后刷新绑定。';
  return authError(error) ?? '未能确认绑定保存，请刷新绑定后核对。';
}

function readError(error: unknown, kind: 'permission' | 'releases'): string {
  if (bindingErrorStatus(error) === 404) return notFoundHint;
  return (
    authError(error) ??
    (kind === 'permission' ? '无法读取绑定权限，请刷新绑定后重试。' : '无法读取发布版本，请刷新绑定后重试。')
  );
}

export function useTaskEscortWorkflowBindings(workflowIds: string[], target: WorkflowBindingTarget | null) {
  const idsKey = JSON.stringify(workflowIds);
  const botId = target?.botId;
  const botOwnerId = target?.botOwnerId;
  const [revision, setRevision] = useState(0);
  const [cards, setCards] = useState<{ key: string; values: Map<string, WorkflowBindingState> }>();
  const active = useRef<{
    key: string;
    signal: AbortSignal;
    pending: Set<string>;
    run: ReturnType<typeof createBindingRequestQueue>;
  } | null>(null);
  const key = JSON.stringify([idsKey, botId, botOwnerId, revision]);

  const patchCard = useCallback(
    (scope: typeof active.current, workflowId: string, patch: Partial<WorkflowBindingState>) => {
      if (!scope || scope.signal.aborted || active.current !== scope) return;
      setCards((previous) => {
        if (!previous || previous.key !== scope.key) return previous;
        const values = new Map(previous.values);
        values.set(workflowId, { ...(values.get(workflowId) ?? loadingWorkflowBinding), ...patch });
        return { key: scope.key, values };
      });
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    const scope = { key, signal, pending: new Set<string>(), run: createBindingRequestQueue(signal) };
    active.current = scope;
    setCards({ key, values: new Map() });
    async function readCard(workflowId: string, exactTarget: WorkflowBindingTarget) {
      try {
        const permission = await scope.run(() => api.getPermission(workflowId, exactTarget, signal));
        if (signal.aborted) return;
        patchCard(scope, workflowId, {
          permission: { kind: 'ready', value: permission },
          releases: { kind: 'loading' },
        });
      } catch (error) {
        patchCard(scope, workflowId, { permission: { kind: 'error', message: readError(error, 'permission') } });
        return;
      }
      // All cards queued their permissions first. Summaries follow in the same pool.
      try {
        const value = await scope.run(() => api.getReleases(workflowId, signal));
        patchCard(scope, workflowId, { releases: { kind: 'ready', value } });
      } catch (error) {
        patchCard(scope, workflowId, { releases: { kind: 'error', message: readError(error, 'releases') } });
      }
    }
    if (botId && botOwnerId) {
      const exactTarget = { botId, botOwnerId };
      for (const workflowId of JSON.parse(idsKey) as string[]) {
        void readCard(workflowId, exactTarget);
      }
    }
    return () => controller.abort();
  }, [key, idsKey, botId, botOwnerId, patchCard]);

  const values = cards?.key === key ? cards.values : undefined;
  const reload = () => {
    if (!active.current?.pending.size) setRevision((value) => value + 1);
  };

  const save = async (workflowId: string, config: WorkflowBindingConfig): Promise<boolean> => {
    const scope = active.current;
    const card = values?.get(workflowId);
    if (
      !scope ||
      scope.key !== key ||
      scope.signal.aborted ||
      scope.pending.has(workflowId) ||
      !target ||
      card?.permission.kind !== 'ready' ||
      !card.permission.value ||
      card.saveError
    )
      return false;
    if (
      config.versionMode === 'lock' &&
      !canUseBindingRelease(
        config.primaryReleaseId,
        card.permission.value,
        card.releases.kind === 'ready' ? card.releases.value.options : [],
      )
    )
      return false;

    scope.pending.add(workflowId);
    patchCard(scope, workflowId, { saving: true });
    try {
      const permission = card.permission.value;
      const value = await scope.run(() => api.saveConfig(workflowId, target, permission, config, scope.signal), 'save');
      if (scope.signal.aborted) return false;
      patchCard(scope, workflowId, { permission: { kind: 'ready', value } });
      return true;
    } catch (error) {
      patchCard(scope, workflowId, { saveError: saveErrorMessage(error) });
      return false;
    } finally {
      scope.pending.delete(workflowId);
      patchCard(scope, workflowId, { saving: false });
    }
  };

  return { scopeKey: key, values, reload, save };
}