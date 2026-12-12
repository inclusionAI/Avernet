import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { managementEvents, managementTime } from '@/domain/taskEscortParity/management';
import type { ManagementCallback } from '@/domain/taskEscortParity/managementTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useManagementMutation } from '@/hooks/taskEscortParity/useManagementMutation';
import { useTaskEscortManagementResource } from '@/hooks/taskEscortParity/useTaskEscortManagement';
import { managementService } from '@/services/taskEscortParity/managementService';
import { managementWrites } from '@/services/taskEscortParity/managementWrites';
import { useCallback, useState } from 'react';
import {
  ManagementCallbackEditor,
  managementCallbackOrigin,
  type ManagementCallbackDraft,
} from './ManagementCallbackEditor';
import {
  ManagementSecretField,
  ManagementWriteFeedback,
  hasManagementIdentity,
  isManagementId,
  managementScopeKey,
} from './ManagementNotificationFields';
import { Fields, ReadState, yesNo } from './ManagementPrimitives';

type Editing = { mode: 'create' } | { mode: 'edit'; configId: string };
type CallbackPanelProps = {
  context: TaskEscortParityContext;
  /** Opt-in for testing the prepared editor contract. TeamClaw leaves it off until dispatch has an egress and payload policy. */
  allowCreateEdit?: boolean;
};

function CallbackPanel({ context, allowCreateEdit }: CallbackPanelProps) {
  const { workflowId, userId } = context;
  const validIdentity = hasManagementIdentity(context);
  const read = useCallback(
    (signal: AbortSignal) => managementService.callbacks(workflowId, userId!, signal),
    [workflowId, userId],
  );
  const resource = useTaskEscortManagementResource(context, 'callbacks', read, validIdentity);
  const mutation = useManagementMutation(context);
  const [editing, setEditing] = useState<Editing | null>(null);
  const configs = resource.data;
  const matchingScope =
    !configs ||
    (configs.every((c) => c.workflowId === workflowId && isManagementId(c.configId)) &&
      new Set(configs.map((c) => c.configId)).size === configs.length);
  const writeDisabled =
    !validIdentity || !matchingScope || resource.loading || !!resource.error || !configs || mutation.pending;
  const selected = editing?.mode === 'edit' ? configs?.find((c) => c.configId === editing.configId) : null;
  const refresh = () => {
    setEditing(null);
    resource.refresh();
  };
  function open(next: Editing) {
    if (!allowCreateEdit || writeDisabled) return;
    mutation.clear();
    setEditing(next);
  }
  function save(input: ManagementCallbackDraft) {
    if (!allowCreateEdit || writeDisabled || !userId || !editing) return;
    if (editing.mode === 'create') {
      if (!input.url) return;
      const { url, ...fields } = input;
      void mutation.run(
        (signal) => managementWrites.createCallback(workflowId, userId, { ...fields, url }, signal),
        '回调已创建',
        refresh,
        refresh,
      );
    } else if (selected) {
      const { url, secret, name, enabled, notifyOn, timeoutMs, maxRetries, retryDelayMs, includeNodeOutput } = input;
      const changes = {
        ...(url ? { url } : {}),
        ...(secret ? { secret } : {}),
        ...(name !== selected.name ? { name } : {}),
        ...(enabled !== selected.enabled ? { enabled } : {}),
        ...(JSON.stringify(notifyOn) !== JSON.stringify(selected.notifyOn) ? { notifyOn } : {}),
        ...(timeoutMs !== selected.timeoutMs ? { timeoutMs } : {}),
        ...(maxRetries !== selected.maxRetries ? { maxRetries } : {}),
        ...(retryDelayMs !== selected.retryDelayMs ? { retryDelayMs } : {}),
        ...(includeNodeOutput !== selected.includeNodeOutput ? { includeNodeOutput } : {}),
      };
      if (!Object.keys(changes).length) {
        setEditing(null);
        return;
      }
      void mutation.run(
        (signal) =>
          managementWrites.updateCallback(workflowId, userId, { configId: selected.configId, changes }, signal),
        '回调已保存',
        refresh,
        refresh,
      );
    }
  }

  function remove(config: ManagementCallback) {
    if (writeDisabled || !userId || editing || config.workflowId !== workflowId || !isManagementId(config.configId))
      return;
    if (!window.confirm(`确认删除回调「${config.name}」？`)) return;
    void mutation.run(
      (signal) => managementWrites.deleteCallback(workflowId, userId, { configId: config.configId }, signal),
      '回调已删除',
      refresh,
      refresh,
    );
  }
  return (
    <section aria-label="HTTP 回调配置" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-medium">HTTP 回调配置</h3>
        {allowCreateEdit && (
          <Button
            size="sm"
            variant="outline"
            disabled={writeDisabled || !!editing}
            onClick={() => open({ mode: 'create' })}
          >
            添加回调
          </Button>
        )}
      </div>
      {!allowCreateEdit && (
        <p className="rounded-lg border border-border bg-muted/30 p-3 text-muted-foreground">
          在回调运行时具备出站目标和发送内容的安全限制前，暂不支持新增或编辑 HTTP 回调。仍可查看和删除现有配置。
        </p>
      )}
      <ReadState resource={resource} />
      <ManagementWriteFeedback {...mutation} />
      {!validIdentity && <p className="text-muted-foreground">请选择工作流并确认登录身份</p>}
      {!matchingScope && (
        <p role="alert" className="text-destructive">
          回调配置与当前工作流不匹配
        </p>
      )}
      {allowCreateEdit && editing && matchingScope && validIdentity && (editing.mode === 'create' || selected) && (
        <ManagementCallbackEditor
          config={selected ?? null}
          disabled={writeDisabled}
          onSave={save}
          onCancel={() => {
            setEditing(null);
            mutation.clear();
          }}
        />
      )}
      {!editing && matchingScope && validIdentity && (
        <>
          {configs?.length === 0 && <Empty compact title="暂无 HTTP 回调配置" />}
          <ul className="space-y-3">
            {configs?.map((c) => (
              <li key={c.configId} className="space-y-3 rounded-lg border border-border p-3">
                <Fields
                  fields={[
                    ['名称', c.name],
                    ['启用', yesNo(c.enabled)],
                    ['回调地址来源', managementCallbackOrigin(c.url)],
                    ['订阅事件', c.notifyOn.map((e) => managementEvents[e] ?? e).join('、') || '无'],
                  ]}
                />
                <details>
                  <summary className="cursor-pointer text-primary">回调详情</summary>
                  <div className="mt-3 space-y-4">
                    <Fields
                      fields={[
                        ['配置 ID', c.configId],
                        ['工作流', c.workflowId],
                        ['超时', `${c.timeoutMs} ms`],
                        ['最大重试次数', c.maxRetries],
                        ['重试间隔', `${c.retryDelayMs} ms`],
                        ['包含节点输出', yesNo(c.includeNodeOutput)],
                        ['创建时间', managementTime(c.createdAtMs)],
                        ['更新时间', managementTime(c.modifiedAtMs)],
                      ]}
                    />
                    <ManagementSecretField label="回调签名密钥" configured={c.hasSecret} />
                    <p className="text-muted-foreground">此面板不会触发回调或发送测试事件。</p>
                  </div>
                </details>
                <div className="flex flex-wrap gap-3">
                  {allowCreateEdit && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={writeDisabled}
                      onClick={() => open({ mode: 'edit', configId: c.configId })}
                    >
                      编辑回调
                    </Button>
                  )}
                  <Button size="sm" variant="destructive" disabled={writeDisabled} onClick={() => remove(c)}>
                    删除回调
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
export function ManagementCallbacks({ context, allowCreateEdit = false }: CallbackPanelProps) {
  return (
    <CallbackPanel
      key={`${managementScopeKey(context)}:${allowCreateEdit}`}
      context={context}
      allowCreateEdit={allowCreateEdit}
    />
  );
}
