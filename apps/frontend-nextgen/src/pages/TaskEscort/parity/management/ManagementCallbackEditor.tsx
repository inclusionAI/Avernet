import { Button } from '@/components/ui/Button';
import { Checkbox } from '@/components/ui/Checkbox';
import { Input } from '@/components/ui/Input';
import type { ManagementCallback } from '@/domain/taskEscortParity/managementTypes';
import type { ManagementCallbackWrite } from '@/domain/taskEscortParity/managementWriteTypes';
import { type FormEvent, useState } from 'react';
import {
  ManagementEventChoices,
  ManagementSecretField,
  isMaskedValue,
  workflowNotificationEvents,
} from './ManagementNotificationFields';

export type ManagementCallbackDraft = Omit<ManagementCallbackWrite, 'url'> & { url?: string };
const defaultEvents = ['workflow_started', 'workflow_succeeded', 'workflow_failed'];
const maxMilliseconds = 2_147_483_647;
const validInteger = (value: string, min: number, max = maxMilliseconds) =>
  !!value.trim() && Number.isSafeInteger(Number(value)) && Number(value) >= min && Number(value) <= max;

function validHttpUrl(value: string): boolean {
  const authority = /^https?:\/\/([^/?#]+)/i.exec(value)?.[1];
  if (!authority || authority.includes('@') || value.length > 1024 || /[\s\\#\x00-\x1f\x7f]/.test(value)) return false;
  try {
    return !!new URL(value).hostname;
  } catch {
    return false;
  }
}

export function managementCallbackOrigin(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.origin : null;
  } catch {
    return null;
  }
}

function isMaskedUrl(value: string): boolean {
  try {
    return Array.from(new URL(value).searchParams.values()).some((part) => isMaskedValue(part));
  } catch {
    return false;
  }
}

export function ManagementCallbackEditor({
  config,
  disabled,
  onSave,
  onCancel,
}: {
  config: ManagementCallback | null;
  disabled: boolean;
  onSave: (input: ManagementCallbackDraft) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(config?.name ?? '');
  // 读取模型中的 URL 可能已被脱敏；仅接受用户主动输入的新地址。
  const [url, setUrl] = useState('');
  const [secret, setSecret] = useState('');
  const [enabled, setEnabled] = useState(config?.enabled ?? true);
  const [events, setEvents] = useState(config?.notifyOn ?? defaultEvents);
  const [timeout, setTimeoutValue] = useState(String(config?.timeoutMs ?? 5000));
  const [retries, setRetries] = useState(String(config?.maxRetries ?? 2));
  const [delay, setDelay] = useState(String(config?.retryDelayMs ?? 1000));
  const [includeNodeOutput, setIncludeNodeOutput] = useState(config?.includeNodeOutput ?? false);
  const [error, setError] = useState('');

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    const nextUrl = url.trim();
    if (!name.trim() || name.trim().length > 255) return setError('请填写名称（最多 255 个字符）');
    const readOrigin = config && managementCallbackOrigin(config.url);
    if (
      nextUrl &&
      (isMaskedUrl(nextUrl) ||
        nextUrl === config?.url ||
        (readOrigin && (nextUrl === readOrigin || nextUrl === `${readOrigin}/`)))
    )
      return setError('请输入新的完整回调地址，不能使用读取地址或掩码；留空则保留原地址');
    if ((!config && !nextUrl) || (nextUrl && !validHttpUrl(nextUrl)))
      return setError('请输入有效的 HTTP(S) 回调地址（不含用户名、密码或片段）');
    if (secret.trim().length > 1024) return setError('签名密钥最多 1024 个字符');
    if (secret.trim() && isMaskedValue(secret.trim())) return setError('请输入实际密钥，不能使用掩码');
    const eventsChanged = !config || events !== config.notifyOn;
    if (eventsChanged && (!events.length || events.some((event) => !workflowNotificationEvents.includes(event))))
      return setError('请选择至少一个受支持的通知事件');
    if (
      (timeout !== String(config?.timeoutMs) && !validInteger(timeout, 1000)) ||
      (retries !== String(config?.maxRetries) && !validInteger(retries, 0, 10)) ||
      (delay !== String(config?.retryDelayMs) && !validInteger(delay, 100))
    )
      return setError('超时至少 1000 ms，重试次数为 0–10，重试间隔至少 100 ms，且均须为整数');
    setError('');
    const signingValue = secret.trim();
    onSave({
      name: name.trim(),
      ...(nextUrl ? { url: nextUrl } : {}),
      ...(signingValue ? { secret: signingValue } : {}),
      enabled,
      notifyOn: events,
      timeoutMs: Number(timeout),
      maxRetries: Number(retries),
      retryDelayMs: Number(delay),
      includeNodeOutput,
    });
  }
  return (
    <form
      aria-label={config ? '编辑 HTTP 回调' : '新增 HTTP 回调'}
      noValidate
      onSubmit={save}
      className="rounded-lg border border-border p-3"
    >
      <fieldset disabled={disabled} className="min-w-0 space-y-4">
        <label className="block space-y-1">
          <span>名称</span>
          <Input required maxLength={255} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="block space-y-1">
          <span>回调地址（URL）</span>
          <Input
            type="url"
            required={!config}
            maxLength={1024}
            autoComplete="off"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder={config ? '留空保留现有地址' : '请输入 HTTP(S) 地址'}
          />
        </label>
        {config && (
          <p className="text-muted-foreground">现有地址仅展示来源，不会用于更新；仅在需要更换时填写完整的新地址。</p>
        )}
        <ManagementSecretField
          label="回调签名密钥"
          configured={!!config?.hasSecret}
          value={secret}
          maxLength={1024}
          onChange={setSecret}
        />
        <label className="flex items-center gap-2">
          <Checkbox checked={enabled} onCheckedChange={setEnabled} /> 启用
        </label>
        <ManagementEventChoices
          available={[...workflowNotificationEvents, ...(config?.notifyOn ?? [])]}
          selected={events}
          onChange={setEvents}
        />
        <div className="grid gap-2 sm:grid-cols-3">
          <label className="space-y-1">
            <span>超时 (ms)</span>
            <Input
              type="number"
              min={1000}
              max={maxMilliseconds}
              step={1}
              value={timeout}
              onChange={(e) => setTimeoutValue(e.target.value)}
            />
          </label>
          <label className="space-y-1">
            <span>最大重试次数</span>
            <Input
              type="number"
              min={0}
              max={10}
              step={1}
              value={retries}
              onChange={(e) => setRetries(e.target.value)}
            />
          </label>
          <label className="space-y-1">
            <span>重试间隔 (ms)</span>
            <Input
              type="number"
              min={100}
              max={maxMilliseconds}
              step={1}
              value={delay}
              onChange={(e) => setDelay(e.target.value)}
            />
          </label>
        </div>
        <label className="flex items-center gap-2">
          <Checkbox checked={includeNodeOutput} onCheckedChange={setIncludeNodeOutput} /> 包含节点输出
        </label>
        {error && (
          <p role="alert" className="text-destructive">
            {error}
          </p>
        )}
        <p className="text-muted-foreground">仅管理配置；不会调用回调地址或发送测试事件。</p>
        <div className="flex justify-end gap-2">
          <Button size="sm" variant="outline" onClick={onCancel}>
            取消
          </Button>
          <Button size="sm" type="submit">
            保存回调
          </Button>
        </div>
      </fieldset>
    </form>
  );
}
