import type { DingTalkAttempt } from '../../api/dingtalk-notifications'

export const buttonClass = 'rounded-md border border-border bg-background px-3 py-1.5 text-xs text-foreground hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50'
export const inputClass = 'rounded-md border border-input bg-background px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'

export const outcomeLabel: Record<DingTalkAttempt['outcome'], string> = {
  accepted: '平台已受理', partial: '平台部分受理', rejected: '平台未受理', unknown: '受理状态未知',
}

const blockedReasonLabels: Readonly<Record<string, string>> = {
  ROBOT_CREDENTIALS_UNAVAILABLE: 'ClawWeb 当前无法取得与原消息机器人匹配的操作凭据，暂不能查询或重发；不代表原消息发送失败。',
  NO_PROCESS_QUERY_KEY: '未保存钉钉回执，无法查询阅读状态。',
  ONLY_CARD_WEB_SUPPORTED: '当前仅支持网页审批卡片通知的此项操作。',
  CARD_NOT_PENDING: '审批已结束或不再待处理，禁止重发原动作链接。',
  LIFECYCLE_EVENT_UNAVAILABLE: '原生命周期事件缺失或不受支持，无法补发；请核对运行日志。',
  LIFECYCLE_EVENT_DISABLED: '当前工作流通知配置未启用原生命周期事件，不能补发。',
  LIFECYCLE_TARGET_UNAVAILABLE: '当前工作流通知配置中没有可用的对应目标，不能补发。',
  LIFECYCLE_CONFIG_CHANGED: '工作流通知配置已变化，请刷新并核对当前配置、机器人与目标。',
  LIFECYCLE_EVENT_NOT_SUBSCRIBED: '原生命周期事件已不在当前工作流通知订阅中，不能补发。',
  WORKFLOW_RECIPIENTS_UNAVAILABLE: '当前工作流通知配置中没有可用的私聊收件人，不能补发。',
  TRUSTED_GROUP_TARGET_UNAVAILABLE: '无法确认原群聊仍是当前配置的可信通知目标，不能重发。',
  WORKFLOW_ASSOCIATION_UNAVAILABLE: '原通知缺少可信的工作流关联，无法执行此操作。',
  LIFECYCLE_NODE_ASSOCIATION_UNAVAILABLE: '原生命周期事件缺少可信的节点关联，无法补发。',
  LIFECYCLE_SUMMARY_UNAVAILABLE: '原事件摘要或可信运行链接不足，无法安全补发。',
  CONFLICTING_ROBOT_EVIDENCE: '历史通知的机器人归属证据存在冲突，无法执行此操作；请联系管理员核对。',
  CARD_OR_ACCESS_CHANGED: '审批状态或操作权限已变化，请刷新后重新核对。',
  MUTATION_FORBIDDEN: '当前账号无权执行此操作。',
  RATE_LIMITED: '操作过于频繁或仍在冷却中，请稍后刷新状态。',
  ACTION_IN_PROGRESS_UNKNOWN: '上次操作仍在处理中或结果未知，请先核对运行日志，避免重复发送。',
}

/** Never display arbitrary backend error details or unknown machine codes. */
export function blockedReasonText(code: string | undefined, fallback: string): string {
  return code && Object.hasOwn(blockedReasonLabels, code) ? blockedReasonLabels[code] : fallback
}

/** Interpret only structured, allowlisted action codes; never render the HTTP client's message/body. */
export function notificationActionErrorText(error: unknown): string {
  if (!error || typeof error !== 'object' || !('body' in error) || typeof error.body !== 'string') return ''
  try {
    const body: unknown = JSON.parse(error.body)
    if (!body || typeof body !== 'object' || Array.isArray(body)) return ''
    const code = 'code' in body ? body.code : 'error' in body ? body.error : undefined
    return blockedReasonText(typeof code === 'string' ? code : undefined, '')
  } catch { return '' }
}

const lifecycleEventLabels: Readonly<Record<string, string>> = {
  workflow_started: '工作流启动', node_started: '节点开始', node_succeeded: '节点成功',
  node_failed: '节点失败', node_rejected: '节点拒绝', node_skipped: '节点跳过',
  workflow_succeeded: '工作流成功', workflow_failed: '工作流失败', workflow_cancelled: '工作流取消',
}

export function lifecycleEventText(event: string | undefined): string {
  return event && Object.hasOwn(lifecycleEventLabels, event) ? lifecycleEventLabels[event] : '未记录或不支持的生命周期事件'
}

/** Defense in depth: evidence is text-only; never expose credentials or actionable URLs. */
export function redactEvidence(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(redactEvidence)
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key,
      /secret|token|authorization|cookie|password|credential/i.test(key) ? '[已隐藏]' : redactEvidence(item),
    ]))
  }
  if (typeof value === 'string') return value.replace(/https?:\/\/[^\s<>"')]+/gi, '[链接已隐藏]')
  return value
}
