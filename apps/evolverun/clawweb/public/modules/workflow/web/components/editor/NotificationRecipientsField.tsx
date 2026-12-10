import { useId } from 'react'
import { isNotificationRecipientTemplate } from '../../editor/notificationValidation'
import { editorIsReadOnly, useEditorStore } from '../../editor/store'
import JsonDraftField, { isRecord } from './JsonDraftField'

const inputClass = 'w-full rounded-md border border-input bg-background px-3 py-2 text-sm focus-visible:outline-primary disabled:opacity-50'

/** Public authoring only: preserve both recipient channels and never resolve templates or look up people. */
export default function NotificationRecipientsField({ nodeId, value, onChange }: { nodeId: string; value: unknown; onChange: (value: unknown) => void }) {
  if (value !== undefined && !isRecord(value)) return <JsonDraftField label="收件目标原始配置" value={value}
    draftKey={`node:${nodeId}:executor.recipients`} onApply={onChange} validate={next => isRecord(next) ? null : '收件目标必须是对象。'} />
  const recipients = isRecord(value) ? value : {}
  return <div className="space-y-4">
    <p className="text-xs text-muted-foreground">配置人员、群或两者。模板必须是完整的 {'{{表达式}}'}，运行时解析为对应数组；显式目标合计最多 100 项，运行时按目标类型和 ID 去重。此处不会查询目录或发送消息。</p>
    <RecipientChannel nodeId={nodeId} channel="users" label="收件人员（people）" idKey="empId" value={recipients.users}
      onChange={next => onChange({ ...recipients, users: next })} />
    <RecipientChannel nodeId={nodeId} channel="groups" label="收件群（groups）" idKey="conversationId" value={recipients.groups}
      onChange={next => onChange({ ...recipients, groups: next })} />
  </div>
}

function RecipientChannel({ nodeId, channel, label, idKey, value, onChange }: {
  nodeId: string; channel: 'users' | 'groups'; label: string; idKey: 'empId' | 'conversationId'; value: unknown; onChange: (value: unknown) => void
}) {
  const id = useId()
  const readOnly = useEditorStore(editorIsReadOnly)
  const pending = useEditorStore(state => Object.keys(state.pendingEdits).length > 0)
  const mode = typeof value === 'string' ? 'template' : 'list'
  return <div className="space-y-2 rounded-md border border-input p-3">
    <label htmlFor={`${id}-mode`} className="block text-sm font-medium">{label}配置方式</label>
    <select id={`${id}-mode`} value={mode} disabled={readOnly || pending} className={inputClass} onChange={event => {
      if (editorIsReadOnly(useEditorStore.getState()) || pending) return
      if (value !== undefined && (!Array.isArray(value) || value.length > 0) && !window.confirm(`切换配置方式会替换「${label}」现有值，确认继续？`)) return
      onChange(event.target.value === 'template' ? '' : [])
    }}><option value="list">显式列表</option><option value="template">模板（template）</option></select>
    {mode === 'template' ? <>
      <label htmlFor={`${id}-template`} className="block text-sm font-medium">{label}模板</label>
      <input id={`${id}-template`} value={value as string} disabled={readOnly || pending} className={inputClass}
        aria-invalid={!isNotificationRecipientTemplate(value as string)} onChange={event => { if (!editorIsReadOnly(useEditorStore.getState()) && !pending) onChange(event.target.value) }} />
      {!isNotificationRecipientTemplate(value as string) && <p role="alert" className="text-xs text-destructive">请填写完整的 {'{{表达式}}'}，不能混合普通文字。</p>}
    </> : <JsonDraftField label={label} value={value} draftKey={`node:${nodeId}:executor.recipients.${channel}`} onApply={onChange}
      description={`JSON 数组，每项包含非空 ${idKey} 和 name；不填写真实配置时不会产生收件人。`}
      validate={next => Array.isArray(next) && next.every(item => isRecord(item)
        && typeof item[idKey] === 'string' && (item[idKey] as string).trim()
        && typeof item.name === 'string' && item.name.trim()) ? null : `必须是包含 ${idKey} 和 name 的数组。`} />}
  </div>
}
