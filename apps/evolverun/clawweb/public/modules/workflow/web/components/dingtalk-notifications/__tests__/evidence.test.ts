import { describe, expect, it } from 'vitest'
import { blockedReasonText, lifecycleEventText, notificationActionErrorText } from '../evidence'

const integratedBackendReasons = [
  ['LIFECYCLE_EVENT_NOT_SUBSCRIBED', '原生命周期事件已不在当前工作流通知订阅中，不能补发。'],
  ['WORKFLOW_RECIPIENTS_UNAVAILABLE', '当前工作流通知配置中没有可用的私聊收件人，不能补发。'],
  ['TRUSTED_GROUP_TARGET_UNAVAILABLE', '无法确认原群聊仍是当前配置的可信通知目标，不能重发。'],
  ['WORKFLOW_ASSOCIATION_UNAVAILABLE', '原通知缺少可信的工作流关联，无法执行此操作。'],
  ['LIFECYCLE_NODE_ASSOCIATION_UNAVAILABLE', '原生命周期事件缺少可信的节点关联，无法补发。'],
  ['LIFECYCLE_SUMMARY_UNAVAILABLE', '原事件摘要或可信运行链接不足，无法安全补发。'],
  ['CONFLICTING_ROBOT_EVIDENCE', '历史通知的机器人归属证据存在冲突，无法执行此操作；请联系管理员核对。'],
] as const

describe('blocked reason translations', () => {
  it.each([
    ['ROBOT_CREDENTIALS_UNAVAILABLE', 'ClawWeb 当前无法取得与原消息机器人匹配的操作凭据'],
    ['NO_PROCESS_QUERY_KEY', '未保存钉钉回执'],
    ['ONLY_CARD_WEB_SUPPORTED', '网页审批卡片'],
    ['CARD_NOT_PENDING', '禁止重发原动作链接'],
    ['LIFECYCLE_EVENT_UNAVAILABLE', '原生命周期事件缺失或不受支持'],
    ['LIFECYCLE_EVENT_DISABLED', '未启用原生命周期事件'],
    ['LIFECYCLE_TARGET_UNAVAILABLE', '没有可用的对应目标'],
    ['LIFECYCLE_CONFIG_CHANGED', '工作流通知配置已变化'],
    ['CARD_OR_ACCESS_CHANGED', '审批状态或操作权限已变化'],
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


describe('integrated backend reason mappings', () => {
  it.each(integratedBackendReasons)('uses fixed safe text for %s in gates and action errors', (code, message) => {
    expect(blockedReasonText(code, '暂不可操作。')).toBe(message)
    for (const field of ['code', 'error']) {
      const body = JSON.stringify({ [field]: code, detail: 'private-backend-detail', message: 'must-not-render' })
      expect(notificationActionErrorText({ body })).toBe(message)
    }
  })

  it('keeps the trusted-group blocker generic for lifecycle and cardweb notifications', () => {
    const message = blockedReasonText('TRUSTED_GROUP_TARGET_UNAVAILABLE', '')
    expect(message).toBe('无法确认原群聊仍是当前配置的可信通知目标，不能重发。')
    expect(message).not.toMatch(/生命周期|审批|pending/)
  })
})

describe('operation credentials explanation', () => {
  it('does not confuse missing operation credentials with a failed original send', () => {
    const message = 'ClawWeb 当前无法取得与原消息机器人匹配的操作凭据，暂不能查询或重发；不代表原消息发送失败。'
    expect(blockedReasonText('ROBOT_CREDENTIALS_UNAVAILABLE', '')).toBe(message)
    expect(notificationActionErrorText({ body: JSON.stringify({ code: 'ROBOT_CREDENTIALS_UNAVAILABLE', detail: 'must-not-render-secret' }) })).toBe(message)
  })
})

describe('safe action errors', () => {
  it.each(['code', 'error'])('translates an allowlisted structured %s without exposing details', (field) => {
    const body = JSON.stringify({ [field]: 'LIFECYCLE_CONFIG_CHANGED', detail: 'private-details', message: 'must-not-render' })
    expect(notificationActionErrorText({ body })).toBe(blockedReasonText('LIFECYCLE_CONFIG_CHANGED', ''))
  })

  it.each([
    undefined, null, 'LIFECYCLE_CONFIG_CHANGED', new Error('private backend details'),
    { body: '<html>private backend details</html>' }, { body: 'null' }, { body: '[]' },
    { body: JSON.stringify({ code: 'toString' }) }, { body: JSON.stringify({ error: 'private backend details' }) },
    { body: JSON.stringify({ message: 'LIFECYCLE_CONFIG_CHANGED' }) },
    { body: JSON.stringify({ code: { name: 'LIFECYCLE_CONFIG_CHANGED' } }) },
  ])('does not display arbitrary exception content: %j', (failure) => {
    expect(notificationActionErrorText(failure)).toBe('')
  })
})

describe('lifecycle event labels', () => {
  it.each([
    ['node_started', '节点开始'], ['node_succeeded', '节点成功'], ['node_failed', '节点失败'],
    ['workflow_started', '工作流启动'], ['workflow_succeeded', '工作流成功'], ['workflow_failed', '工作流失败'],
  ])('labels %s', (event, label) => {
    expect(lifecycleEventText(event)).toBe(label)
  })

  it.each([undefined, '', 'future_event', 'toString'])('does not invent an event for %s', (event) => {
    expect(lifecycleEventText(event)).toBe('未记录或不支持的生命周期事件')
  })
})
