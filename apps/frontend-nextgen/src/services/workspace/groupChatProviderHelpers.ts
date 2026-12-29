/**
 * GroupChatProvider 纯函数辅助——WS URL 构造、human 身份标识格式化、群聊 ws 帧 payload 装配。
 * 从 groupChatProvider.ts 拆出，便于独立单测并控制 Provider 文件体积。
 */
import type { DeliveryStatusView } from '@/domain/collaboration/types';
import type { GroupChatInput } from '@tc-chat/adapters';
import { resolveUserId } from './botSessionService';
import type { GroupChatRequest } from './groupChatProvider';

/** human 身份的 WS `bot_uuid`：mine 返回的 human bot_id 已带 human 前缀则原样使用，否则补前缀。 */
export function toHumanBotUuid(identityId: string): string {
  return /^human[_-]/.test(identityId) ? identityId : `human_${identityId}`;
}

/**
 * 构造群聊 ws 帧 payload（GroupChatInput）——字段保真透传（根因 C，对齐 open-claw useGroupChat.ts:846-862
 * + SDK buildBCSChatRequest 期望）：
 *   - query ← params.content（桥路径顶层 content 由 buildRequestParams 产；直接路径 send 顶层 content）。
 *   - botUuid 优先调用方传入（桥 @指定 bot），缺省 toHumanBotUuid(identityId) 兜底（直接路径不回归）。
 *   - mentionAll/replyToMessageId/panelContext/isInject 桥 extra 透传（GroupChatInput 已声明此五字段）。
 */
export function buildGroupChatPayload(params: GroupChatRequest, groupId: string, identityId: string): GroupChatInput {
  const payload: GroupChatInput = {
    query: params.content,
    groupId,
    sessionId: params.sessionId,
    senderId: resolveUserId(identityId),
    botUuid: params.botUuid ?? toHumanBotUuid(identityId),
  };
  if (params.mentions && params.mentions.length > 0) payload.mentions = params.mentions;
  if (params.mentionAll) payload.mentionAll = params.mentionAll;
  if (params.replyToMessageId) payload.replyToMessageId = params.replyToMessageId;
  if (params.attachments && params.attachments.length > 0) {
    payload.attachments = params.attachments as unknown as GroupChatInput['attachments'];
  }
  if (params.panelContext !== undefined) payload.panelContext = params.panelContext;
  if (params.isInject !== undefined) payload.isInject = params.isInject;
  return payload;
}

interface LocationLike {
  protocol: string;
  host: string;
}

/**
 * 构造协作群消息 WebSocket URL：同源 ws(s) + token 查询参数。
 * 不写死域名——protocol/host 取自 locationLike 或 window.location。
 */
export function buildGroupWsUrl({
  token,
  locationLike,
  wsOrigin,
}: {
  token: string;
  locationLike?: LocationLike;
  wsOrigin?: string;
}): string {
  if (wsOrigin) {
    return `${wsOrigin}/openapi/v1/collaboration/messages/ws?token=${encodeURIComponent(token)}`;
  }
  const location = locationLike ?? (typeof window !== 'undefined' ? (window.location as LocationLike) : undefined);
  const protocol = location?.protocol === 'https:' ? 'wss:' : 'ws:';
  const host = location?.host || 'localhost';
  return `${protocol}//${host}/openapi/v1/collaboration/messages/ws?token=${encodeURIComponent(token)}`;
}

/**
 * 部署态 WebSocket 直连网关 origin 解析。
 *
 * 背景：部分宿主的 HTTP 代理不拦截 WebSocket 连接（`new WebSocket(url)` 不走 fetch 通道）。
 * 本地 dev 使用 dev-server proxy；部署态可由构建配置注入网关 origin。
 *
 * 策略：
 * - 本地开发（localhost / 127.0.0.1）：返回 undefined，`buildGroupWsUrl` 退回同源拼接，走 dev-server proxy。
 * - 部署态：根据公开的 `TEAMCLAW_DEV_ENV` 构建变量选取 PRE/PROD 网关，不依赖宿主域名规则。
 */
export function resolveGroupGatewayOrigin(hostname?: string): string | undefined {
  // Dev servers may use an SSO-compatible custom hostname; all dev traffic
  // must still use the same-origin proxy (including WebSocket Upgrade).
  if (process.env.NODE_ENV === 'development') return undefined;
  const host = hostname ?? (typeof window !== 'undefined' ? window.location.hostname : '');
  // 本地开发：dev-server proxy（ws:true）处理 WebSocket Upgrade，保持同源
  if (!host || host === 'localhost' || host === '127.0.0.1') return undefined;
  // 部署态：直连网关绕过不支持 Upgrade 的 HTTP 代理。
  const env = typeof TEAMCLAW_DEV_ENV !== 'undefined' ? TEAMCLAW_DEV_ENV : undefined;
  const isProd = env ? env === 'PROD' : !host.includes('-pre') && !host.includes('-dev');
  // typeof 守卫：jest / SSR 等未注入 define 的环境不会 ReferenceError
  const gwPre = typeof TEAMCLAW_WS_GW_PRE !== 'undefined' ? TEAMCLAW_WS_GW_PRE : '';
  const gwProd = typeof TEAMCLAW_WS_GW_PROD !== 'undefined' ? TEAMCLAW_WS_GW_PROD : '';
  const gwHttp = isProd ? gwProd : gwPre;
  if (!gwHttp) return undefined;
  return gwHttp;
}

/** 部署态 WebSocket 直连网关 origin（wss://），本地开发返回 undefined。 */
export function resolveGroupWsOrigin(hostname?: string): string | undefined {
  return resolveGroupGatewayOrigin(hostname)?.replace(/^https/, 'wss');
}

/**
 * 匹配服务端「在线修改 scope 后关闭连接」的 view_scope_changed 事件帧。
 * 兼容 method / type / event 三种载体（具体帧形以联调为准，匹配从宽）。
 */
export function isViewScopeChangedFrame(message: unknown): boolean {
  if (!message || typeof message !== 'object') return false;
  const frame = message as Record<string, unknown>;
  return (
    frame.method === 'view_scope_changed' || frame.type === 'view_scope_changed' || frame.event === 'view_scope_changed'
  );
}

/**
 * 匹配服务端「消息投递状态变更」的 message.delivery.updated 事件帧。
 * 兼容 method / type / event 三种载体（与 isViewScopeChangedFrame 同模式）。
 */
export function isDeliveryUpdatedFrame(message: unknown): boolean {
  if (!message || typeof message !== 'object') return false;
  const frame = message as Record<string, unknown>;
  return (
    frame.method === 'message.delivery.updated' ||
    frame.type === 'message.delivery.updated' ||
    frame.event === 'message.delivery.updated'
  );
}

/** Old servers omit task; malformed projections never block chat or delivery rendering. */
export function parseTaskDeliveryView(value: unknown): import('@/domain/collaboration/types').TaskDeliveryView | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const task = value as Record<string, unknown>;
  if (!['task_ref', 'summary', 'manager_id', 'worker_id', 'worker_name'].every((key) => typeof task[key] === 'string') ||
      !task.task_ref || !task.worker_id ||
      !['queued_at', 'last_activity_at'].every((key) => typeof task[key] === 'number' && Number.isFinite(task[key])) ||
      !['started_at', 'finished_at'].every((key) => task[key] === null || (typeof task[key] === 'number' && Number.isFinite(task[key]))) ||
      typeof task.timed_out !== 'boolean') return undefined;
  const task_id = typeof task.task_id === 'string' && task.task_id.trim() ? task.task_id : undefined;
  return { ...task, task_id } as unknown as import('@/domain/collaboration/types').TaskDeliveryView;
}

function parseDelivery(value: unknown): DeliveryStatusView | null {
  if (!value || typeof value !== 'object') return null;
  const payload = value as Record<string, unknown>;
  // 必要字段校验
  if (
    typeof payload.delivery_id !== 'string' ||
    typeof payload.message_id !== 'string' ||
    typeof payload.target_bot_id !== 'string' ||
    typeof payload.status !== 'string' ||
    typeof payload.state_version !== 'number'
  ) {
    return null;
  }
  return {
    task: parseTaskDeliveryView(payload.task),
    delivery_id: payload.delivery_id,
    message_id: payload.message_id,
    target_bot_id: payload.target_bot_id,
    flow_kind: (payload.flow_kind as import('@/domain/collaboration/types').DeliveryFlowKind) ?? 'group',
    kind: (payload.kind as import('@/domain/collaboration/types').DeliveryType) ?? 'send',
    status: payload.status as import('@/domain/collaboration/types').DeliveryStatus,
    state_version: payload.state_version,
    run_id: typeof payload.run_id === 'string' ? payload.run_id : null,
    wait_reason: (payload.wait_reason as import('@/domain/collaboration/types').DeliveryWaitReason) ?? null,
    admission_error: typeof payload.admission_error === 'string' ? payload.admission_error : null,
    content_preview: typeof payload.content_preview === 'string' ? payload.content_preview : null,
  };
}

/**
 * 从 message.delivery.updated 事件帧中安全提取 DeliveryStatusView 载荷。
 * 帧形为 { method/event/type: 'message.delivery.updated', params/payload: DeliveryStatusView }。
 */
export function parseDeliveryStatusView(frame: unknown): DeliveryStatusView | null {
  if (!frame || typeof frame !== 'object') return null;
  const f = frame as Record<string, unknown>;
  return parseDelivery(f.params ?? f.payload);
}

/** 仅处理匹配本连接 chat.send 的成功响应。注入上下文不产生待回复项。 */
export function parseQueueAdmission(response: unknown, preview: string): DeliveryStatusView[] {
  const admission = (response as { queue_admission?: { message_id?: string; deliveries?: unknown[] } } | null)?.queue_admission;
  if (!Array.isArray(admission?.deliveries)) return [];
  const result: DeliveryStatusView[] = [];
  for (const raw of admission.deliveries) {
    const row = parseDelivery(raw);
    if (row && row.message_id === admission.message_id && row.flow_kind === 'group' && row.kind === 'send') {
      result.push({ ...row, content_preview: row.content_preview ?? preview });
    }
  }
  return result;
}

/**
 * chat.send 提交侧已知拒绝话术 → 用户可见文案(单一来源)。
 * BCS 只有消息提交 seam 会产出这些 message;Provider 的兜底广播判定与
 * useChatSendErrorToasts 的 toast 话术映射共用此表。
 */
export const CHAT_SEND_REJECTION_REASONS: Array<[RegExp, string]> = [
  [/speaking lease required/, '需先获取发言权才能在 Caller 群发言'],
  [/speaking lease rejected/, '发言权已失效或被抢占，请重新获取后发送'],
  [/caller identity missing/, '登录身份缺失，请刷新页面重新连接后再发送'],
  [/caller target requires human speech/, '该会话仅支持真人 Caller 发言'],
  [/participant absent/i, '当前身份未加入会话，请先加入后再发言'],
];

/**
 * 失败应答是否携带已知 chat.send 提交侧拒绝话术。
 * 在途请求 id 精确匹配的兜底：这些特征只可能来自消息提交流(补丁时序或
 * 帧路径丢掉 id 追踪时仍可见)，未知失败话术不在此列、不得误报。
 */
export function isChatSendRejectionFrame(message: unknown): boolean {
  if (!message || typeof message !== 'object') return false;
  const frame = message as Record<string, unknown>;
  if (frame.type !== 'res' || frame.ok !== false) return false;
  const text = (frame.error as { message?: unknown } | undefined)?.message;
  if (typeof text !== 'string') return false;
  return CHAT_SEND_REJECTION_REASONS.some(([pattern]) => pattern.test(text));
}
