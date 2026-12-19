import { Button } from '@/components/ui/Button';
import { Empty } from '@/components/ui/Empty';
import { managementEvents } from '@/domain/taskEscortParity/management';
import type { ManagementNotificationWrite } from '@/domain/taskEscortParity/managementWriteTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useManagementMutation } from '@/hooks/taskEscortParity/useManagementMutation';
import { useTaskEscortManagementResource } from '@/hooks/taskEscortParity/useTaskEscortManagement';
import { managementService } from '@/services/taskEscortParity/managementService';
import { managementWrites } from '@/services/taskEscortParity/managementWrites';
import { useCallback, useState } from 'react';
import { ManagementNotificationEditor } from './ManagementNotificationEditor';
import {
  ManagementSecretField,
  ManagementWriteFeedback,
  hasManagementIdentity,
  managementScopeKey,
} from './ManagementNotificationFields';
import { Fields, ReadState, yesNo } from './ManagementPrimitives';

export { ManagementCallbacks } from './ManagementCallbackPanel';

function NotificationPanel({ context }: { context: TaskEscortParityContext }) {
  const { workflowId, userId } = context;
  const validIdentity = hasManagementIdentity(context);
  const read = useCallback(
    (signal: AbortSignal) => managementService.notification(workflowId, userId!, signal),
    [workflowId, userId],
  );
  const resource = useTaskEscortManagementResource(context, 'notification', read, validIdentity);
  const mutation = useManagementMutation(context);
  const [editing, setEditing] = useState(false);
  const config = resource.data;
  const matchingScope = !config || config.workflowId === workflowId;
  const writeDisabled = !validIdentity || !matchingScope || resource.loading || !!resource.error || mutation.pending;
  const refresh = () => {
    setEditing(false);
    resource.refresh();
  };
  function save(input: ManagementNotificationWrite) {
    if (writeDisabled || !userId || !editing) return;
    void mutation.run(
      (signal) => managementWrites.saveNotification(workflowId, userId, input, signal),
      '通知配置已保存',
      refresh,
      refresh,
    );
  }
  function remove() {
    if (writeDisabled || !userId || !config || editing) return;
    if (!window.confirm('确认删除此工作流的钉钉通知配置？')) return;
    void mutation.run(
      (signal) => managementWrites.deleteNotification(workflowId, userId, signal),
      '通知配置已删除',
      refresh,
      refresh,
    );
  }
  return (
    <section aria-label="钉钉工作流通知配置" className="space-y-4">
      <h3 className="text-sm font-medium">钉钉工作流通知配置</h3>
      <ReadState resource={resource} />
      <ManagementWriteFeedback {...mutation} />
      {!validIdentity && <p className="text-muted-foreground">请选择工作流并确认登录身份</p>}
      {!matchingScope && (
        <p role="alert" className="text-destructive">
          通知配置与当前工作流不匹配
        </p>
      )}
      {editing && matchingScope && validIdentity && (
        <ManagementNotificationEditor
          config={config}
          disabled={writeDisabled}
          onSave={save}
          onCancel={() => {
            setEditing(false);
            mutation.clear();
          }}
        />
      )}
      {!editing && validIdentity && matchingScope && !resource.loading && !resource.error && (
        <>
          {config === null && <Empty compact title="尚未配置工作流通知" />}
          {config && (
            <>
              <Fields
                fields={[
                  ['robotCode', config.robotCode],
                  ['默认失败通知标题', config.onFailureMessageTitle],
                  ['包含运行链接', yesNo(config.onFailureMessageIncludeRunLink)],
                ]}
              />
              <ManagementSecretField label="appSecret" configured={config.hasSecret} />
              <div className="space-y-2">
                <h4 className="font-medium">订阅事件</h4>
                <p>
                  {config.notifyOn === null
                    ? '未显式配置（使用服务端旧版事件策略）'
                    : config.notifyOn.length
                    ? config.notifyOn.map((e) => managementEvents[e] ?? e).join('、')
                    : '未订阅任何事件'}
                </p>
                {config.notifyOn?.length === 0 && (
                  <p className="text-muted-foreground">旧版工作流仍可能发送默认失败通知。</p>
                )}
              </div>
              <section aria-label="事件消息配置" className="space-y-3">
                <h4 className="font-medium">事件消息配置</h4>
                <div className="space-y-3">
                  {Object.entries(config.eventOptions).map(([event, options]) => (
                    <section
                      key={event}
                      aria-label={`${managementEvents[event] ?? event}消息配置`}
                      className="min-w-0 space-y-3 rounded-lg border border-border bg-muted/20 p-4"
                    >
                      <h5 className="font-medium">{managementEvents[event] ?? event}</h5>
                      <Fields
                        fields={[
                          ['标题', options.title],
                          ['包含运行链接', yesNo(options.includeRunLink)],
                          ['包含节点输出', yesNo(options.includeNodeOutput)],
                          ['包含最终总结输出', yesNo(options.includeFinalOutput)],
                          ['最大输出字段数', options.maxOutputFields],
                          ['字段值长度上限', options.maxOutputValueLen],
                        ]}
                      />
                    </section>
                  ))}
                  {!Object.keys(config.eventOptions).length && (
                    <p className="text-muted-foreground">未配置事件级覆盖</p>
                  )}
                </div>
              </section>
              <Fields
                fields={[
                  [
                    '单聊通知人',
                    config.onFailureUsers.length ? (
                      <ul>
                        {config.onFailureUsers.map((u) => (
                          <li key={u.userId}>
                            {u.name ? `${u.name} · ` : ''}
                            {u.userId}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      '暂无通知人'
                    ),
                  ],
                  [
                    '群聊通知群',
                    config.onFailureGroups.length ? (
                      <ul>
                        {config.onFailureGroups.map((g) => (
                          <li key={g.openConversationId}>
                            {g.name ? `${g.name} · ` : ''}
                            {g.openConversationId}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      '暂无通知群'
                    ),
                  ],
                ]}
              />
            </>
          )}
          <div className="flex flex-wrap gap-3">
            <Button
              size="sm"
              variant="outline"
              disabled={writeDisabled}
              onClick={() => {
                mutation.clear();
                setEditing(true);
              }}
            >
              {config ? '编辑通知配置' : '配置通知'}
            </Button>
            {config && (
              <Button size="sm" variant="destructive" disabled={writeDisabled} onClick={remove}>
                删除通知配置
              </Button>
            )}
          </div>
        </>
      )}
    </section>
  );
}

export function ManagementNotification({ context }: { context: TaskEscortParityContext }) {
  return <NotificationPanel key={managementScopeKey(context)} context={context} />;
}
