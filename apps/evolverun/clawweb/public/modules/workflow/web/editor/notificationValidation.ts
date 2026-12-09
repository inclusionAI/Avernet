import { isRecord } from './contracts'

import { isNotificationRecipientTemplate } from '../../shared/notification-template'
export { isNotificationRecipientTemplate } from '../../shared/notification-template'

const text = (value: unknown, nonempty = false) => typeof value === 'string' && (!nonempty || !!value.trim())
const keys = (value: Record<string, unknown>, allowed: string[]) => Object.keys(value).every(key => allowed.includes(key))

/** Editor save/deploy gate; deliberately mirrors the strict notification v1 author contract. */
export function notificationConfigError(executor: Record<string, unknown>): string | null {
  if (!keys(executor, ['type', 'title', 'summary', 'fields', 'content', 'recipients'])) return '通知配置包含 v1 不支持的字段，请在完整 JSON 中检查。'
  if (!text(executor.title, true)) return '通知标题必须是非空字符串。'
  for (const key of ['summary', 'content']) {
    if (Object.hasOwn(executor, key) && !text(executor[key])) return `通知 ${key} 必须是字符串。`
  }
  if (Object.hasOwn(executor, 'fields') && (!Array.isArray(executor.fields) || executor.fields.some(field =>
    !isRecord(field) || !keys(field, ['label', 'value']) || !text(field.label, true) || !text(field.value)))) return '通知字段必须包含非空 label 和字符串 value。'
  if (!isRecord(executor.recipients) || !keys(executor.recipients, ['users', 'groups'])) return '通知收件目标必须是仅包含 users / groups 的对象。'
  let count = 0
  let deferred = false
  for (const channel of ['users', 'groups']) {
    if (!Object.hasOwn(executor.recipients, channel)) continue
    const value = executor.recipients[channel]
    if (typeof value === 'string') {
      if (!isNotificationRecipientTemplate(value)) return '收件模板必须是运行时支持的完整路径模板，不能混合普通文字或表达式。'
      deferred = true
    } else {
      const idKey = channel === 'users' ? 'empId' : 'conversationId'
      if (!Array.isArray(value) || value.some(target => !isRecord(target)
        || !keys(target, [idKey, 'name']) || !text(target[idKey], true) || !text(target.name, true))) return `通知 ${channel} 必须是包含 ${idKey} 和 name 的非空字符串对象数组。`
      count += value.length
    }
  }
  if (count > 100) return '人员与群的显式目标合计最多 100 项。'
  if (count === 0 && !deferred) return '至少配置一名收件人、一个群或一个完整收件模板。'
  return null
}
