import { describe, expect, it } from 'vitest'
import { blockedReasonText } from '../evidence'

describe('blocked reason translations', () => {
  it.each([
    ['ROBOT_CREDENTIALS_UNAVAILABLE', '钉钉机器人凭据不可用'],
    ['NO_PROCESS_QUERY_KEY', '未保存钉钉回执'],
    ['ONLY_CARD_WEB_SUPPORTED', '网页审批卡片'],
    ['CARD_NOT_PENDING', '禁止重发原动作链接'],
    ['MUTATION_FORBIDDEN', '无权执行'],
    ['RATE_LIMITED', '冷却中'],
    ['ACTION_IN_PROGRESS_UNKNOWN', '结果未知'],
  ])('translates %s', (code, explanation) => {
    expect(blockedReasonText(code, '暂不可操作。')).toContain(explanation)
  })

  it.each([undefined, '', 'UNKNOWN_BACKEND_CODE', 'toString', '<img src=x onerror=alert(1)>', 'private backend details'])('uses safe fallback for %s', (code) => {
    expect(blockedReasonText(code, '暂不可操作，请刷新后核对。')).toBe('暂不可操作，请刷新后核对。')
  })
})
