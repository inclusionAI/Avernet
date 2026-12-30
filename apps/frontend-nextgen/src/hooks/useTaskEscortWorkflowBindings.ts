/** Task Escort workflow binding hook: component state orchestration over the service layer. */
import type { BotServiceMode } from '@/domain/botWorkshop';
import {
  bindingVersionPolicy,
  canUseBindingRelease,
  type WorkflowBindingConfig,
  type WorkflowBindingPermission,
  type WorkflowBindingReleases,
  type WorkflowBindingTarget,
} from '@/domain/taskEscortWorkflowBinding';
import {
  taskEscortWorkflowBindingService as api,
  bindingErrorStatus,
  bindingRejectionHint,
} from '@/services/taskEscortWorkflowBinding';
import { createBindingRequestQueue } from '@/utils/taskEscortWorkflowBindingQueue';
import { useCallback, useEffect, useRef, useState } from 'react';

type ReadState<T> =
  | { kind: 'loading' }
  | { kind: 'ready'; value: T }
  | { kind: 'error'; message: string; accessDenied?: boolean };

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

export const missingGrantHint = '当前 Bot 和 Owner 没有此工作流的精确执行授权。请联系工作流管理员核对授权后刷新绑定。';
const accessHint = '无法访问此绑定，请核对你的 Bot 访问权限和工作流执行授权后刷新绑定。';
const authHint = '缺少 ClawWeb 验证身份，请从支持 ClawWeb 登录的入口打开，再刷新绑定。';
const notFoundHint = '未找到工作流或绑定接口，请确认 ClawWeb 部署后刷新绑定。';

function saveErrorMessage(error: unknown): string {
  const status = bindingErrorStatus(error);
  if (status === 400) return bindingRejectionHint(error) ?? '绑定配置被拒绝，请刷新绑定后重试。';
  if (status === 401) return authHint;
  if (status === 403) return '无权修改此绑定，请核对你的 Bot 管理权限后刷新绑定。';
  if (status === 409) return '绑定已在别处更新，本次未保存。请刷新绑定，核对最新配置后再试。';
  if (status === 404) return '未找到工作流、绑定接口或原权限记录，请在 ClawWeb 核对后刷新绑定。';
  return '未能确认绑定保存，请刷新绑定后核对。';
}

function readError(status: number | null, kind: 'permission' | 'releases'): string {
  if (status === 401) return authHint;
  if (status === 403) return accessHint;
  if (status === 404) return notFoundHint;
  return kind === 'permission' ? '无法读取绑定权限，请刷新绑定后重试。' : '无法读取发布版本，请刷新绑定后重试。';
}

export function bindingCardPolicy(state: WorkflowBindingState, serviceMode: BotServiceMode, editable: boolean) {
  const permission = state.permission.kind === 'ready' ? state.permission.value : null;
  const history = state.releases.kind === 'ready' ? state.releases.value : null;
  const policy = bindingVersionPolicy(serviceMode, permission, history);
  const accessDenied = state.releases.kind === 'error' && state.releases.accessDenied;
  return { ...policy, canManage: editable === true && policy.canManage && !accessDenied };
}

export function useTaskEscortWorkflowBindings(
  workflowIds: string[],
  target: WorkflowBindingTarget | null,
  serviceMode: BotServiceMode,
  editable: boolean,
) {
  const idsKey = JSON.stringify(workflowIds);
  const botId = target?.botId;
  const botOwnerId = target?.botOwnerId;
  const [revision, setRevision] = useState(0);
  const [cards, setCards] = useState<{ key: string; values: Map<string, WorkflowBindingState> }>();
  const active = useRef<{
    key: string;
    signal: AbortSignal;
    values: Map<string, WorkflowBindingState>;
    pending: Set<string>;
    run: ReturnType<typeof createBindingRequestQueue>;
  } | null>(null);
  const key = JSON.stringify([idsKey, botId, botOwnerId, serviceMode, editable, revision]);

  const patchCard = useCallback(
    (scope: typeof active.current, workflowId: string, patch: Partial<WorkflowBindingState>) => {
      if (!scope || scope.signal.aborted || active.current !== scope) return;
      const values = new Map(scope.values);
      values.set(workflowId, { ...(values.get(workflowId) ?? loadingWorkflowBinding), ...patch });
      scope.values = values;
      setCards({ key: scope.key, values });
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    const values = new Map<string, WorkflowBindingState>();
    const scope = { key, signal, values, pending: new Set<string>(), run: createBindingRequestQueue(signal) };
    active.current = scope;
    setCards({ key, values });
    // Record denials before the pool hands this slot to a waiting save, including one for this same card.
    async function readReleases(workflowId: string, exactTarget: WorkflowBindingTarget) {
      try {
        const value = await api.getReleases(workflowId, exactTarget, signal);
        patchCard(scope, workflowId, { releases: { kind: 'ready', value } });
      } catch (error) {
        const status = bindingErrorStatus(error);
        const accessDenied = status === 401 || status === 403 || status === 404;
        patchCard(scope, workflowId, {
          releases: { kind: 'error', message: readError(status, 'releases'), accessDenied },
        });
      }
    }

    async function readCard(workflowId: string, exactTarget: WorkflowBindingTarget) {
      try {
        const permission = await scope.run(() => api.getPermission(workflowId, exactTarget, signal));
        if (signal.aborted) return;
        patchCard(scope, workflowId, {
          permission: { kind: 'ready', value: permission },
          releases: permission ? { kind: 'loading' } : { kind: 'not-requested' },
        });
        // All cards queued their permissions first. Summaries follow in the same pool.
        if (permission) await scope.run(() => readReleases(workflowId, exactTarget));
      } catch (error) {
        patchCard(scope, workflowId, {
          permission: { kind: 'error', message: readError(bindingErrorStatus(error), 'permission') },
        });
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
      // A previously captured submit must not reuse a grant superseded by a read-back or access error.
      scope.values.get(workflowId) !== card ||
      !target ||
      card?.permission.kind !== 'ready' ||
      !card.permission.value
    )
      return false;
    const permission = card.permission.value;
    const eligible = (current: WorkflowBindingState | undefined) => {
      if (current?.permission.kind !== 'ready' || current.permission.value !== permission || current.saveError)
        return false;
      const policy = bindingCardPolicy(current, serviceMode, editable);
      if (!policy.canManage) return false;
      return config.versionMode === 'follow'
        ? policy.allowFollow
        : canUseBindingRelease(config.primaryReleaseId, permission, policy.options);
    };
    if (!eligible(card)) return false;

    scope.pending.add(workflowId);
    patchCard(scope, workflowId, { saving: true });
    try {
      const value = await scope.run(async () => {
        // Release access can change while queued. Never substitute a new grant or revision for this draft.
        if (active.current !== scope || !eligible(scope.values.get(workflowId))) return null;
        return api.saveConfig(workflowId, target, permission, config, scope.signal);
      }, 'save');
      if (!value || scope.signal.aborted) return false;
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
