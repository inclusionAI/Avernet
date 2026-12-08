import { Button } from '@/components/ui/Button';
import { Checkbox } from '@/components/ui/Checkbox';
import { Input } from '@/components/ui/Input';
import type { ManagementEventOptions, ManagementNotification } from '@/domain/taskEscortParity/managementTypes';
import type { ManagementNotificationWrite } from '@/domain/taskEscortParity/managementWriteTypes';
import { type FormEvent, useState } from 'react';
import { ManagementNotificationEventOptions } from './ManagementNotificationEventOptions';
import {
  ManagementEventChoices,
  ManagementSecretField,
  isMaskedValue,
  workflowNotificationEvents,
} from './ManagementNotificationFields';
import { ManagementNotificationRecipients, type RecipientDraft } from './ManagementNotificationRecipients';

const defaultEvents = ['node_failed', 'workflow_failed', 'workflow_succeeded'];

export function ManagementNotificationEditor({
  config,
  disabled,
  onSave,
  onCancel,
}: {
  config: ManagementNotification | null;
  disabled: boolean;
  onSave: (input: ManagementNotificationWrite) => void;
  onCancel: () => void;
}) {
  const [robotCode, setRobotCode] = useState(config?.robotCode ?? '');
  const [secret, setSecret] = useState('');
  const [users, setUsers] = useState<RecipientDraft[]>(
    () => config?.onFailureUsers.map((u) => ({ id: u.userId, name: u.name ?? '' })) ?? [],
  );
  const [groups, setGroups] = useState<RecipientDraft[]>(
    () => config?.onFailureGroups.map((g) => ({ id: g.openConversationId, name: g.name ?? '' })) ?? [],
  );
  const [title, setTitle] = useState(config?.onFailureMessageTitle ?? '');
  const [includeRunLink, setIncludeRunLink] = useState(config?.onFailureMessageIncludeRunLink ?? true);
  const [legacy, setLegacy] = useState(config?.notifyOn === null);
  const [events, setEvents] = useState(config?.notifyOn ?? defaultEvents);
  const [options, setOptions] = useState<Record<string, ManagementEventOptions>>(config?.eventOptions ?? {});
  const [error, setError] = useState('');

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    if (!robotCode.trim() || (!config?.hasSecret && !secret.trim()))
      return setError('robotCode 和新 appSecret 为必填项');
    if (robotCode.trim().length > 255 || secret.trim().length > 255)
      return setError('robotCode 和 appSecret 最多 255 个字符');
    if (!legacy && events.some((item) => !workflowNotificationEvents.includes(item)))
      return setError('请移除不受支持的订阅事件，或选用服务端旧版事件策略');
    if (secret.trim() && isMaskedValue(secret.trim())) return setError('请输入实际密钥，不能使用掩码');
    if ([...users, ...groups].some((r) => !r.id.trim())) return setError('通知人和通知群标识不能为空');
    if ([users, groups].some((list) => new Set(list.map((r) => r.id.trim())).size !== list.length))
      return setError('通知人或通知群标识不能重复');
    if (
      Object.values(options).some((option) =>
        [option.maxOutputFields, option.maxOutputValueLen].some(
          (n) => n !== undefined && (!Number.isSafeInteger(n) || n < 0),
        ),
      )
    )
      return setError('输出字段上限必须为非负整数');
    setError('');
    onSave({
      robotCode: robotCode.trim(),
      ...(secret.trim() ? { appSecret: secret.trim() } : {}),
      onFailureUsers: users.map((u) => ({ userId: u.id.trim(), ...(u.name.trim() ? { name: u.name.trim() } : {}) })),
      onFailureGroups: groups.map((g) => ({
        openConversationId: g.id.trim(),
        ...(g.name.trim() ? { name: g.name.trim() } : {}),
      })),
      onFailureMessageTitle: title.trim() || null,
      onFailureMessageIncludeRunLink: includeRunLink,
      ...(!legacy ? { notifyOn: events } : {}),
      eventOptions: options,
    });
  }
  return (
    <form
      aria-label={config ? '编辑通知配置' : '创建通知配置'}
      noValidate
      onSubmit={save}
      className="space-y-3 rounded-lg border border-border p-3"
    >
      <fieldset disabled={disabled} className="min-w-0 space-y-4">
        <label className="block space-y-2">
          <span>robotCode</span>
          <Input required maxLength={255} value={robotCode} onChange={(e) => setRobotCode(e.target.value)} />
        </label>
        <ManagementSecretField
          label="appSecret"
          configured={!!config?.hasSecret}
          value={secret}
          onChange={setSecret}
          maxLength={255}
          required={!config?.hasSecret}
        />
        <label className="flex items-center gap-2">
          <Checkbox checked={legacy} onCheckedChange={setLegacy} /> 使用服务端旧版事件策略
        </label>
        {!legacy && (
          <ManagementEventChoices
            available={[...workflowNotificationEvents, ...(config?.notifyOn ?? [])]}
            selected={events}
            onChange={setEvents}
          />
        )}
        {!legacy && !events.length && (
          <p className="text-muted-foreground">未选择显式事件；旧版工作流仍可能发送默认失败通知。</p>
        )}
        <ManagementNotificationEventOptions
          events={legacy ? defaultEvents : events}
          options={options}
          onChange={setOptions}
        />
        <ManagementNotificationRecipients recipients={users} onChange={setUsers} />
        <ManagementNotificationRecipients group recipients={groups} onChange={setGroups} />
        <label className="block space-y-2">
          <span>默认失败通知标题</span>
          <Input value={title} onChange={(e) => setTitle(e.target.value)} />
        </label>
        <label className="flex items-center gap-2">
          <Checkbox checked={includeRunLink} onCheckedChange={setIncludeRunLink} /> 默认失败通知包含运行链接
        </label>
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button size="sm" variant="outline" onClick={onCancel}>
            取消
          </Button>
          <Button size="sm" type="submit">
            保存通知配置
          </Button>
        </div>
      </fieldset>
    </form>
  );
}
