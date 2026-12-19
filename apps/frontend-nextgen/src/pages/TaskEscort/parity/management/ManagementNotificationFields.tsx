import { Checkbox } from '@/components/ui/Checkbox';
import { Input } from '@/components/ui/Input';
import { managementEvents } from '@/domain/taskEscortParity/management';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useId } from 'react';

export const workflowNotificationEvents = [
  'workflow_started',
  'node_started',
  'node_succeeded',
  'node_failed',
  'node_rejected',
  'node_skipped',
  'workflow_succeeded',
  'workflow_failed',
  'workflow_cancelled',
];
export const managementScopeKey = (context: TaskEscortParityContext) =>
  JSON.stringify([context.scopeKey, context.userId, context.workflowId, context.ready]);
export const isManagementId = (value: string | undefined): value is string =>
  !!value && value === value.trim() && value !== '.' && value !== '..' && !/[\x00-\x1f\x7f]/.test(value);
export const hasManagementIdentity = (context: TaskEscortParityContext) =>
  context.ready &&
  !!context.scopeKey.trim() &&
  isManagementId(context.userId) &&
  isManagementId(context.workflowId) &&
  (!context.workflow || context.workflow.id === context.workflowId);

export function ManagementWriteFeedback({
  pending,
  error,
  success,
}: {
  pending: boolean;
  error: string | null;
  success: string | null;
}) {
  if (pending)
    return (
      <p role="status" className="text-muted-foreground">
        正在提交…
      </p>
    );
  if (error)
    return (
      <p role="alert" className="text-destructive">
        {error}
      </p>
    );
  if (success)
    return (
      <p role="status" className="text-success">
        {success}
      </p>
    );
  return null;
}

export function ManagementSecretField({
  label,
  configured,
  value = '',
  onChange,
  maxLength,
  required,
}: {
  label: string;
  configured: boolean;
  value?: string;
  onChange?: (value: string) => void;
  maxLength?: number;
  required?: boolean;
}) {
  const id = useId();
  return (
    <div className="space-y-2">
      <label htmlFor={id}>{label}</label>
      <Input
        id={id}
        type="password"
        value={value}
        maxLength={maxLength}
        required={required}
        readOnly={!onChange}
        disabled={!onChange}
        onChange={onChange ? (event) => onChange(event.target.value) : undefined}
        autoComplete={onChange ? 'new-password' : 'off'}
        placeholder={configured ? (onChange ? '留空保留现有密钥' : '已配置（不读取凭证）') : '未配置'}
      />
      <p className="text-muted-foreground">
        {configured ? '服务端凭证已隐藏；掩码不可作为密钥复用。' : '服务端未配置密钥。'}
      </p>
    </div>
  );
}

export const isMaskedValue = (value: string) => /^(?:\*{2,}|•{2,}|\[已隐藏\]$|REDACTED$)/i.test(value);

export function ManagementEventChoices({
  available,
  selected,
  onChange,
}: {
  available: string[];
  selected: string[];
  onChange: (events: string[]) => void;
}) {
  return (
    <div role="group" aria-label="订阅事件" className="space-y-2">
      <h4 className="font-medium">订阅事件</h4>
      <div className="grid gap-2 sm:grid-cols-2">
        {Array.from(new Set([...available, ...selected])).map((event) => (
          <label key={event} className="flex items-center gap-2">
            <Checkbox
              checked={selected.includes(event)}
              onCheckedChange={(checked) =>
                onChange(checked ? [...selected, event] : selected.filter((item) => item !== event))
              }
            />
            {managementEvents[event] ?? event}
          </label>
        ))}
      </div>
    </div>
  );
}
