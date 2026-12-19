import type { WorkflowNotification } from '../../utils/workflow-notifications'
import type { NodeExecution } from '@avernet/clawweb-shared/web/types'

export const FLOW = 'notification-test-run'
export const AUDIT = `/api/runs/${FLOW}/dingtalk-notifications`
export const NOW = 1_796_659_200_000
export function businessNotification(patch: Partial<WorkflowNotification> = {}): WorkflowNotification {
  return {
    notificationId: 'notice-1', flowId: FLOW, nodeId: 'inform', workflowId: 'notification-workflow', createdAt: NOW,
    snapshot: { schemaVersion: 1, title: '检查完成通知', summary: '只读摘要', fields: [{ label: '结果', value: '检查完成' }],
      content: '消息正文\n保留原始换行', recipients: [
        { targetType: 'user', targetId: 'test-person', name: '收件人 A' },
        { targetType: 'group', targetId: 'test-group', name: '通知测试群' },
      ] },
    deliveries: [
      { targetKey: 'person-key', targetType: 'user', targetId: 'test-person', targetName: '收件人 A', status: 'accepted',
        attemptId: 'attempt-user', updatedAt: NOW + 1000, receipt: { outcome: 'accepted', httpStatus: 200, processQueryKey: 'test-receipt' } },
      { targetKey: 'group-key', targetType: 'group', targetId: 'test-group', targetName: '通知测试群', status: 'unknown', updatedAt: NOW + 2000 },
    ], ...patch,
  }
}
export function notificationNode(patch: Partial<NodeExecution> = {}): NodeExecution {
  return {
    flow_id: FLOW, node_id: 'inform', node_title: '通知节点', executor_type: 'notification', status: 'succeeded',
    phase: 'P1', triggered_by: null, branch_id: null, session_key: null, session_id: null, embedded_session_key: null,
    started_at: String(NOW), completed_at: String(NOW + 3000), duration_ms: 3000, input_json: null, output_json: notificationOutput(),
    error_text: null, token_usage_json: null, system_context_json: null, progress_message: null, resolved_prompt: null, attempt: 1, ...patch,
  }
}
export function json(value: unknown, status = 200) { return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } }) }

export function notificationOutput(notification = businessNotification()): string {
  return JSON.stringify({ notificationId: notification.notificationId, detailUrl: `/runs/${notification.flowId}`,
    acceptance: 'unknown', counts: { accepted: 1, unknown: 1 }, notification })
}
