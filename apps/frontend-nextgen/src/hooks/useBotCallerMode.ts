/** useBotCallerMode —— Caller 模式判定（遗留问题：caller Bot 需明确标识 + 引导）。
 *
 * 判定口径（与 botSessionService 的行为分支一致，值不区分大小写）：
 *   - 目录 call_type 显式为 'caller' → true；'owner'、缺省或未知值 → false，不猜测、不探测。
 *
 * 数据源是目录/列表接口族的 call_type 字段（后端下发为前置依赖，Dima 2026120700121286865）。
 * 2026-12-07 产品拍板移除编辑器 caller-context 兜底探测：编辑器接口被复用作列表发现通道
 * 语义错位、流量随 Bot 数线性增长；字段未下发期间标识整体不显示，待后端 follow-up 落地。
 */
export function useBotCallerMode(botId: string | null, ownerId?: string, callType?: string): boolean {
  // ownerId 保留好友/协作上下文的寻址语义位，同步判定不消费。
  if (!botId) return false;
  return callType?.trim().toLowerCase() === 'caller';
}
