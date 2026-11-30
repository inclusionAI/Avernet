import type { DingTalkAttempt } from '../../api/dingtalk-notifications'

export const buttonClass = 'rounded-md border border-border bg-background px-3 py-1.5 text-xs text-foreground hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50'
export const inputClass = 'rounded-md border border-input bg-background px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'

export const outcomeLabel: Record<DingTalkAttempt['outcome'], string> = {
  accepted: '平台已受理', partial: '平台部分受理', rejected: '平台未受理', unknown: '受理状态未知',
}

const blockedReasonLabels: Readonly<Record<string, string>> = {
  ROBOT_CREDENTIALS_UNAVAILABLE: '钉钉机器人凭据不可用，请联系管理员检查配置。',
  NO_PROCESS_QUERY_KEY: '未保存钉钉回执，无法查询阅读状态。',
  ONLY_CARD_WEB_SUPPORTED: '当前仅支持网页审批卡片通知的此项操作。',
  CARD_NOT_PENDING: '审批已结束或不再待处理，禁止重发原动作链接。',
  MUTATION_FORBIDDEN: '当前账号无权执行此操作。',
  RATE_LIMITED: '操作过于频繁或仍在冷却中，请稍后刷新状态。',
  ACTION_IN_PROGRESS_UNKNOWN: '上次操作仍在处理中或结果未知，请先核对运行日志，避免重复发送。',
}

/** Never display arbitrary backend error details or unknown machine codes. */
export function blockedReasonText(code: string | undefined, fallback: string): string {
  return code && Object.hasOwn(blockedReasonLabels, code) ? blockedReasonLabels[code] : fallback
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
