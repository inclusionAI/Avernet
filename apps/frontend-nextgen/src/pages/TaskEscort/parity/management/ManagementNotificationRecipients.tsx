import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';

export interface RecipientDraft {
  id: string;
  name: string;
}

export function ManagementNotificationRecipients({
  group = false,
  recipients,
  onChange,
}: {
  group?: boolean;
  recipients: RecipientDraft[];
  onChange: (recipients: RecipientDraft[]) => void;
}) {
  const label = group ? '通知群' : '通知人';
  const update = (index: number, field: keyof RecipientDraft, value: string) =>
    onChange(recipients.map((recipient, i) => (i === index ? { ...recipient, [field]: value } : recipient)));
  return (
    <section aria-label={group ? '群聊通知群' : '单聊通知人'} className="space-y-3 rounded-lg border border-border p-3">
      <div className="flex items-center justify-between gap-2">
        <h4 className="font-medium">{group ? '群聊通知群' : '单聊通知人'}</h4>
        <Button size="sm" variant="outline" onClick={() => onChange([...recipients, { id: '', name: '' }])}>
          添加{label}
        </Button>
      </div>
      {recipients.length === 0 && <p className="text-muted-foreground">暂无{label}</p>}
      {recipients.map((recipient, index) => (
        <div key={index} className="grid items-end gap-2 sm:grid-cols-[1fr_1fr_auto]">
          <label className="min-w-0 space-y-1">
            <span>
              {group ? 'openConversationId' : 'userId'} {index + 1}
            </span>
            <Input required value={recipient.id} onChange={(event) => update(index, 'id', event.target.value)} />
          </label>
          <label className="min-w-0 space-y-1">
            <span>
              {group ? '群名' : '姓名'} {index + 1}（可选）
            </span>
            <Input value={recipient.name} onChange={(event) => update(index, 'name', event.target.value)} />
          </label>
          <Button
            size="sm"
            variant="outline"
            aria-label={`移除${label} ${index + 1}`}
            onClick={() => onChange(recipients.filter((_, i) => i !== index))}
          >
            移除
          </Button>
        </div>
      ))}
    </section>
  );
}
