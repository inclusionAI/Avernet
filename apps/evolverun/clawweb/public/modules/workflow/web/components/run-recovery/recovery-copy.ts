import type { FlowRun } from '@avernet/clawweb-shared/web/types'

// The server reconstructs the launch; the browser never supplies a command or a session.
export const rerunDescription = '在原 Bot 的新会话中，按原工作流和启动参数重新发起整条运行。无法还原启动输入时不会发送。'
export const freshRetryDescription = '在原 Bot 的新会话中发送重试命令，只针对原 Run 的失败节点。'

export function confirmRunRerun(run: Pick<FlowRun, 'flow_id' | 'origin_bot_id'>): boolean {
  if (!run.origin_bot_id) return false
  return window.confirm(`确认重跑 ${run.flow_id}？\n发起 Bot：${run.origin_bot_id}\n${rerunDescription} 整条工作流可能重复业务操作。`)
}
