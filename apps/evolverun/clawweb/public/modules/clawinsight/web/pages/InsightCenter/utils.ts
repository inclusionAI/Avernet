import type { CompletionState, ImprovementView } from '../../types/insight'

const unresolvedReasons: Record<string, string> = {
  owner_handoff: '需负责人进一步处理',
  user_continued: '用户已继续原会话，本次修复已停止',
  code_defect: '需要修改代码',
  need_more_info: '缺少必要信息',
  no_action_needed: '未发现需要修复的问题',
  unresolved: '尚未确认问题已解决',
  failed: '任务执行失败',
  canceled: '任务已取消',
}

// A re-dispatch can still carry verification fields from the preceding attempt.
export function awaitingRepair(item: ImprovementView | null): boolean {
  if (item?.latestEvolveTaskType !== 'runtime_repair' || !item.latestEvolveTaskId
    || !['ACTIVE', 'IN_PROGRESS'].includes(item.status.toUpperCase())) return false
  if (item.appliedEvolveTaskId === item.latestEvolveTaskId) return false
  const outcome = item.latestRepairResult?.outcome
  return !outcome || !Object.hasOwn(unresolvedReasons, outcome)
}

export function unresolvedRepairReason(item: ImprovementView | null): string | null {
  if (item?.status.toUpperCase() !== 'ACTIVE' || item.latestEvolveTaskType !== 'runtime_repair') return null
  const result = item.latestRepairResult
  if (!result || !Object.hasOwn(unresolvedReasons, result.outcome)) return null
  return result.summary?.trim() || unresolvedReasons[result.outcome]
}

type BotNameOption = { botId: string; botName: string; ownerUserId?: string }

/** Resolve display names at the same (owner, bot) granularity as Insight data. */
export function resolveBotName(options: BotNameOption[], ownerUserId: string | undefined, botId: string): string {
  const scoped = options.find((bot) => bot.botId === botId && bot.ownerUserId === ownerUserId)
  return scoped?.botName || botId
}

export const failureClassText: Record<string, string> = {
  TOOL_FAILURE: '工具或环境失败',
  USER_INTERRUPTION: '用户中断',
  AGENT_FAILURE: 'Agent 执行失败',
  REQUIREMENT_MISUNDERSTANDING: '需求理解偏差',
  SYSTEM_FAILURE: '系统异常',
  TIMEOUT: '执行超时',
  UNKNOWN: '待归类',
  COMPLETED: '已完成',
}

export const completionText: Record<CompletionState, string> = {
  0: '未完成',
  1: '已完成',
  2: '未知',
  3: '已中止',
}

export function formatRate(value: number | null): string {
  return value == null ? '—' : `${(value * 100).toFixed(value * 100 % 1 === 0 ? 0 : 1)}%`
}

export function formatCompactDate(value: string): string {
  const compact = value.replaceAll('-', '').slice(0, 8)
  if (!/^\d{8}$/.test(compact)) return value
  return `${compact.slice(4, 6)}/${compact.slice(6, 8)}`
}

export function formatDateTime(value: string | number | null | undefined): string {
  if (value == null || value === '') return '—'
  const date = typeof value === 'number'
    ? new Date(value < 10_000_000_000 ? value * 1000 : value)
    : new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).format(date)
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return '—'
  const value = Math.max(0, Math.round(seconds))
  if (value < 60) return `${value} 秒`
  if (value < 3600) return `${Math.floor(value / 60)} 分 ${value % 60} 秒`
  return `${Math.floor(value / 3600)} 小时 ${Math.floor((value % 3600) / 60)} 分`
}

export function formatMessageRange(range: [number, number]): string {
  return `${range[0]}–${Math.max(range[0], range[1] - 1)}`
}

export function jsonText(value: unknown): string {
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value ?? '')
  }
}

export function createRequestId(prefix: string): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}-${crypto.randomUUID()}`
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2)}`
}
