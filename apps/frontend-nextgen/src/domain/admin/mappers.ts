// DTO ⇄ Domain 映射（管理后台）。纯函数，无副作用。
// 参考实现：src/services/botWorkshop/botMapper.ts 的 mapBotDto / mapBotList。
// 分页响应统一按通用 BackendApiPage<T> 读取（page.items/total/page/pageSize/hasMore）。

import type { BackendApiPage, BackendUnknownRecord } from '@/services/backendApi/types';
import type {
  Space,
  SpaceJoinStatus,
  SpaceListResult,
  SpaceMember,
  SpaceMemberListResult,
  SpaceRole,
  SpaceType,
  WorkOrder,
  WorkOrderItemType,
  WorkOrderListResult,
  WorkOrderStatus,
} from './models';
import { noticeTypeMeta, resolveWorkOrderType, WORK_ORDER_STATUS_LABEL, WORK_ORDER_TYPE_META } from './workOrderMeta';

const asString = (value: unknown) => (typeof value === 'string' && value.trim() ? value.trim() : undefined);
const asNumber = (value: unknown) => (typeof value === 'number' && Number.isFinite(value) ? value : undefined);
// 严格 bool：仅 `true`/`false` 命中；null / undefined / 字符串 / 数字 全部返回 undefined，
// 让 model.isRead?: boolean 表达"未读状态未知"，避免把 approval-only 工单(null) 误标为未读。
const asBool = (value: unknown) => (typeof value === 'boolean' ? value : undefined);

const UNKNOWN_SUFFIX = 'UNKNOWN' as const;

/** 好友申请/空间加入等驳回模板共用的理由前缀。 */
const REJECT_REASON_PREFIX = '拒绝原因：';
/** 好友申请被拒通知的统一正文开头（HUMAN2BOT / BOT2BOT 模板一致）。 */
const FRIEND_REJECT_BASE = '你的 Bot 好友申请未通过。';
/** 好友申请被拒通知的 event_type；空间加入/共同编辑类模板已由后端拼好理由，不在此列。 */
const FRIEND_REVIEWED_EVENT_TYPES = new Set(['HUMAN2BOT_FRIEND_REVIEWED', 'BOT2BOT_FRIEND_REVIEWED']);

/**
 * 工单详情 content 为结构化对象（SPACE_JOIN 形态：space_id/space_name/applicant_user_id/
 * applicant_name/reason）；列表/通知 content 已是字符串，原样透传不走此处。
 * 提取对象中的展示文案；空间申请对象只给「动作 + 空间」，申请人/理由交给 drawer 的 dl 行，避免重复。
 */
function todoTargetFrom(contentObj: BackendUnknownRecord | undefined, bizType: string) {
  if (bizType !== 'TODO' || !contentObj) return undefined;
  const target = contentObj.target;
  if (typeof target !== 'object' || target === null || Array.isArray(target)) return undefined;
  const rawTarget = target as BackendUnknownRecord;
  const todoId = asString(rawTarget.todoId);
  const focus = asString(rawTarget.focus);
  if (!todoId || focus !== 'interaction') return undefined;
  return { todoId, focus } as const;
}

function bbsTargetFrom(contentObj: BackendUnknownRecord | undefined, bizType: string) {
  if (bizType !== 'BBS' || !contentObj) return undefined;
  const target = contentObj.target;
  if (typeof target !== 'object' || target === null || Array.isArray(target)) return undefined;
  const rawTarget = target as BackendUnknownRecord;
  const topicId = asString(rawTarget.topicId);
  const rawPostIds = contentObj.post_ids;
  const legacyFirstPostId = Array.isArray(rawPostIds) ? asString(rawPostIds[0]) : undefined;
  // An aggregate notification is read in event order: its deep link starts at
  // the first event, while target.postId is retained for older payloads.
  const postId =
    asString(contentObj.first_post_id) ?? legacyFirstPostId ?? asString(rawTarget.postId);
  if (!topicId) return undefined;
  return postId ? { topicId, postId } : { topicId };
}

function synthesizeContentDisplay(contentObj: BackendUnknownRecord): string {
  // 消息类通知使用 { text: string } 承载正文；优先按纯文本透传，保留内部换行。
  const text = asString(contentObj.text);
  if (text) return text;
  // NOTICE 类详情（如 SPACE_JOIN_REVIEWED）content 形如 { legacy_value: "你加入空间「X」的申请已通过。" }，
  // legacy_value 已是后端合成好的展示文案，直接透传，避免落到 space_name/reason 分支返回空串。
  // 注：新契约下展示文案优先取顶层 summary（见 mapWorkOrderDto），legacy_value 仅作旧 payload 兜底。
  const legacy = asString(contentObj.legacy_value);
  if (legacy) return legacy;
  const spaceName = asString(contentObj.space_name);
  if (spaceName) return `申请加入空间「${spaceName}」`;
  return asString(contentObj.reason) ?? '';
}

/**
 * 被拒通知正文合成：后端好友申请驳回通知的 content 形如
 * `{ text: "你的 Bot 好友申请未通过。", review_remark: "<理由>" }`，理由未嵌进 text，
 * 与空间加入/共同编辑类驳回模板（…未通过。拒绝原因：<理由>）形态不一致。此处对齐既有模板。
 *
 * 兼容两类存量：content 对象无 review_remark（回退工单顶层 review_remark）；更早的通知
 * content 只持久化了理由文本本身（用统一正文开头还原「…未通过。拒绝原因：<理由>」）。
 * 正文已含「拒绝原因：」时直接返回，避免重复拼接。
 */
function withRejectReason(base: string, rejectRemark: string | undefined): string {
  if (!rejectRemark || base.includes(REJECT_REASON_PREFIX)) return base;
  const head = base.trim() === rejectRemark ? FRIEND_REJECT_BASE : base;
  return `${head}${REJECT_REASON_PREFIX}${rejectRemark}`;
}

/** 识别后端好友申请通知的固定正文（含历史文案），避免把固定文案误当成理由。 */
function looksLikeFriendReviewCopy(text: string): boolean {
  return (
    text.startsWith('你的 Bot 好友申请') ||
    text.startsWith('Bot 好友申请') ||
    text.startsWith('人机好友申请') ||
    text.includes('好友申请未通过')
  );
}

function spaceTypeFrom(dto: BackendUnknownRecord): SpaceType {
  const v = asString(dto.space_type)?.toUpperCase();
  if (v === 'TEAM') return 'TEAM';
  if (v === 'PERSONAL') return 'PERSONAL';
  return UNKNOWN_SUFFIX as SpaceType;
}

function spaceRoleFrom(dto: BackendUnknownRecord, key = 'current_user_role'): SpaceRole {
  const v = asString((dto as Record<string, unknown>)[key])?.toUpperCase();
  // OWNER/ADMINISTRATOR are legacy persisted aliases of the canonical ADMIN role.
  if (v === 'ADMIN' || v === 'OWNER' || v === 'ADMINISTRATOR') return 'ADMIN';
  if (v === 'MEMBER') return 'MEMBER';
  return UNKNOWN_SUFFIX as SpaceRole;
}

function memberRoleFrom(dto: BackendUnknownRecord): SpaceRole {
  const v = asString(dto.role)?.toUpperCase();
  if (v === 'ADMIN' || v === 'OWNER' || v === 'ADMINISTRATOR') return 'ADMIN';
  if (v === 'MEMBER') return 'MEMBER';
  return UNKNOWN_SUFFIX as SpaceRole;
}

function workOrderStatusFrom(dto: BackendUnknownRecord): WorkOrderStatus {
  // 契约不对称：列表 VO 用 status，工单/通知详情 VO 用 work_order_status。详情字段名优先，列表兜底。
  const v = asString(dto.work_order_status ?? dto.status)?.toUpperCase();
  if (v === 'PENDING') return 'PENDING';
  if (v === 'APPROVED') return 'APPROVED';
  if (v === 'REJECTED') return 'REJECTED';
  return UNKNOWN_SUFFIX as WorkOrderStatus;
}

function workOrderItemTypeFrom(dto: BackendUnknownRecord): WorkOrderItemType {
  const v = asString(dto.item_type)?.toUpperCase();
  if (v === 'APPROVAL') return 'APPROVAL';
  // 后端 WorkOrderItemType 枚举为 APPROVAL/NOTICE；model 对外统一 NOTIFICATION，翻译 NOTICE→NOTIFICATION。
  if (v === 'NOTIFICATION' || v === 'NOTICE') return 'NOTIFICATION';
  return UNKNOWN_SUFFIX as WorkOrderItemType;
}

function joinStatusFrom(dto: BackendUnknownRecord): SpaceJoinStatus | undefined {
  const v = asString(dto.join_status)?.toUpperCase();
  if (v === 'JOINED') return 'JOINED';
  if (v === 'APPLYING') return 'APPLYING';
  if (v === 'NOT_JOINED') return 'NOT_JOINED';
  // 未给 join_status 时返回 undefined（卡片按 currentUserRole / isCreator 推断）
  return v ? (UNKNOWN_SUFFIX as SpaceJoinStatus) : undefined;
}

export function mapSpaceDto(dto: BackendUnknownRecord): { item: Space; warnings: string[] } {
  const warnings: string[] = [];
  const spaceType = spaceTypeFrom(dto);
  if (spaceType === UNKNOWN_SUFFIX) warnings.push('未知空间类型');
  const role = spaceRoleFrom(dto);
  const item: Space = {
    spaceId: asNumber(dto.space_id) ?? 0,
    spaceCode: asString(dto.space_code) ?? '',
    spaceName: asString(dto.space_name) ?? '未命名空间',
    spaceType,
    currentUserRole: asString(dto.current_user_role) ? role : undefined,
    isCreator: asBool(dto.is_creator),
    creatorUserId: asString(dto.creator_user_id),
    creatorUserName: asString(dto.creator_user_name),
    joinStatus: joinStatusFrom(dto),
    memberCount: asNumber(dto.member_count) ?? 0,
    ownerCount: asNumber(dto.owner_count),
    botCount: asNumber(dto.bot_count),
    gmtCreate: asString(dto.gmt_create),
    gmtModified: asString(dto.gmt_modified) ?? '',
  };
  return { item, warnings };
}

export function mapSpaceMemberDto(dto: BackendUnknownRecord): { item: SpaceMember; warnings: string[] } {
  const warnings: string[] = [];
  const role = memberRoleFrom(dto);
  if (role === UNKNOWN_SUFFIX) warnings.push('未知成员角色');
  const item: SpaceMember = {
    userId: asString(dto.user_id) ?? '',
    userName: asString(dto.user_name) ?? asString(dto.user_id) ?? '',
    displayName: asString(dto.display_name),
    role,
    botPermissionCount: asNumber(dto.bot_permission_count),
    isCreator: asBool(dto.is_creator) ?? false,
    gmtModified: asString(dto.gmt_modified) ?? '',
  };
  return { item, warnings };
}

export function mapWorkOrderDto(dto: BackendUnknownRecord): { item: WorkOrder; warnings: string[] } {
  const warnings: string[] = [];
  let itemType = workOrderItemTypeFrom(dto);
  const status = workOrderStatusFrom(dto);
  const eventType = asString(dto.event_type);

  // 详情 VO（GET work-orders/{id}）不带 item_type：按 event_type 推断分类，
  // 否则 itemType=UNKNOWN 会让 drawer 走进通知分支、审批 dl 不渲染。
  if (itemType === UNKNOWN_SUFFIX && eventType) {
    const meta = WORK_ORDER_TYPE_META[eventType];
    if (meta?.category === 'APPROVAL') itemType = 'APPROVAL';
    else if (meta?.category === 'NOTICE') itemType = 'NOTIFICATION';
  }
  if (itemType === UNKNOWN_SUFFIX) warnings.push('未知 item_type');
  if (status === UNKNOWN_SUFFIX) warnings.push('未知 status');

  const bizType = asString(dto.biz_type) ?? '';
  // content 契约不对称：详情为结构化对象（见 synthesizeContentDisplay），列表/通知为字符串。
  // content = 列表/铃铛用的合成文案（保留）；contentRaw = 详情抽屉用的原始 JSON（仅对象 content 填充）。
  const rawContent = dto.content;
  const contentObj =
    typeof rawContent === 'object' && rawContent !== null && !Array.isArray(rawContent)
      ? (rawContent as BackendUnknownRecord)
      : undefined;
  const bbsTarget = bbsTargetFrom(contentObj, bizType);
  const todoTarget = todoTargetFrom(contentObj, bizType);
  const contentDisplay =
    typeof rawContent === 'string'
      ? asString(rawContent) ?? ''
      : contentObj
      ? synthesizeContentDisplay(contentObj)
      : '';
  // 列表/详情均有顶层 summary（与 content 同级，后端合成好的展示文案）：有则优先，替代 content.legacy_value。
  const summary = asString(dto.summary);
  // 好友申请被拒通知（HUMAN2BOT/BOT2BOT_FRIEND_REVIEWED）：后端 content 形如
  // { text: "你的 Bot 好友申请未通过。", review_remark: "<理由>" }，与空间加入/共同编辑类
  // 驳回模板不同，理由未嵌进 text。此处对齐既有模板形态（拒绝原因内嵌正文一句话），
  // 在展示层合成，存量已驳回通知（content 已持久化 review_remark）同样生效。
  // 理由来源依次回退：content.review_remark → 工单顶层 review_remark → 更早存量通知
  // 仅持久化了理由文本的字符串 content（通知详情 VO 无顶层 review_remark 时也能还原）。
  // 仅限好友申请被拒的通知事件；空间加入/共同编辑类正文已由后端拼好，避免跨模板误改。
  // 仅通知类条目：「我发起的」详情（APPROVAL）dl 区已有「审批意见」，避免正文重复展示。
  // 仅 REJECTED：APPROVED 时 owner 意见并非「拒绝原因」，拼上会语义错误。
  const isFriendRejectedNotice =
    itemType === 'NOTIFICATION' &&
    status === 'REJECTED' &&
    !!eventType &&
    FRIEND_REVIEWED_EVENT_TYPES.has(eventType);
  const legacyRawReason =
    isFriendRejectedNotice &&
    typeof rawContent === 'string' &&
    rawContent.trim() !== FRIEND_REJECT_BASE &&
    !looksLikeFriendReviewCopy(rawContent) &&
    !rawContent.includes(REJECT_REASON_PREFIX)
      ? asString(rawContent)
      : undefined;
  const rejectRemark = isFriendRejectedNotice
    ? asString(contentObj?.review_remark) ?? asString(dto.review_remark) ?? legacyRawReason
    : undefined;
  // { text } 是消息正文信封，应按纯文本展示；其他结构化对象仍保留 JSON 详情。
  // 已能合成被拒正文时优先展示合成文案，避免退化成 JSON。
  const contentRaw =
    contentObj && !asString(contentObj.text) && !rejectRemark
      ? JSON.stringify(contentObj, null, 2)
      : undefined;
  // apply_reason / applicant_* 在详情里藏在 content 内，在列表里位于顶层；顶层优先、对象兜底。
  const applyReason = asString(dto.apply_reason) ?? (contentObj ? asString(contentObj.reason) : undefined);
  const applicantUserId =
    asString(dto.applicant_user_id) ?? (contentObj ? asString(contentObj.applicant_user_id) : undefined);
  const applicantName = asString(dto.applicant_name) ?? (contentObj ? asString(contentObj.applicant_name) : undefined);
  // session_url：详情藏 content 对象内，列表 VO 可能在顶层；顶层优先、对象兜底。仅非空字符串透传，抽屉据此渲染外链按钮。
  const sessionUrl = asString(dto.session_url) ?? (contentObj ? asString(contentObj.session_url) : undefined);
  // detail_url（bot-public-risk-check）：BOT_PUBLIC_RISK 通知的检测工单外链藏在 content 对象内；顶层优先、对象兜底。
  const detailUrl =
    asString((dto as Record<string, unknown>).detail_url) ?? (contentObj ? asString(contentObj.detail_url) : undefined);

  const typeMeta =
    itemType === 'APPROVAL'
      ? resolveWorkOrderType(eventType, 'APPROVAL')
      : noticeTypeMeta(asString(dto.notification_category));
  const item: WorkOrder = {
    itemId: asString(dto.item_id) ?? '',
    itemType,
    workOrderId: asNumber(dto.work_order_id) ?? 0,
    workOrderNo: asString(dto.work_order_no),
    notificationId: asNumber(dto.notification_id) ?? 0,
    notificationCategory: asString(dto.notification_category),
    bizType,
    // 契约更新后 biz_id 为字符串（如 "10001"），兼容历史数字
    bizId: asString(dto.biz_id) ?? String(asNumber(dto.biz_id) ?? ''),
    applicantUserId,
    applicantName,
    applyReason,
    reviewerUserId: asString(dto.reviewer_user_id),
    reviewerUserName: asString(dto.reviewer_user_name),
    reviewRemark: asString(dto.review_remark),
    reviewedAt: asString(dto.reviewed_at),
    recipientUserId: asString(dto.recipient_user_id),
    eventType: eventType ?? '',
    title: asString(dto.title) ?? '',
    // content 取「summary ?? contentDisplay」后仍不含被拒理由（summary 由后端合成、只取
    // content.text），rejectRemark 场景须在最终展示文案上拼接才能透出。
    content: withRejectReason(summary ?? contentDisplay, rejectRemark),
    contentRaw,
    sessionUrl,
    bbsTarget,
    todoTarget,
    detailUrl,
    status,
    statusLabel: WORK_ORDER_STATUS_LABEL[status],
    typeLabel: typeMeta.label,
    typeTone: typeMeta.tone,
    isRead: asBool(dto.is_read) ?? false,
    readAt: asString(dto.read_at),
    env: asString(dto.env),
    canApprove: asBool(dto.can_approve) ?? false,
    gmtCreated: asString(dto.gmt_created),
    gmtModified: asString(dto.gmt_modified) ?? '',
  };
  return { item, warnings };
}

/**
 * 通用分页映射：BackendApiPage<DTO> → { items: Domain[], total, page, pageSize, hasMore, warnings }。
 * 容错：真实后端可能返回 `list/page_no/page_size`（契约更新确认），故优先读通用字段，回退读 list/page_no/page_size。
 */
function mapList<Dto extends BackendUnknownRecord, Domain>(
  page: BackendApiPage<Dto> | undefined,
  mapOne: (dto: Dto) => { item: Domain; warnings: string[] },
): { items: Domain[]; total?: number; page: number; pageSize: number; hasMore?: boolean; warnings: string[] } {
  const raw = (page ?? {}) as BackendApiPage<Dto> & { list?: Dto[]; page_no?: number; page_size?: number };
  const rows = raw.items ?? raw.list ?? [];
  const results = rows.map(mapOne);
  return {
    items: results.map((r) => r.item),
    total: raw.total,
    page: raw.page ?? raw.page_no ?? 1,
    pageSize: raw.pageSize ?? raw.page_size ?? 20,
    hasMore: raw.hasMore,
    warnings: results.flatMap((r) => r.warnings),
  };
}

export function mapWorkOrderList(page?: BackendApiPage<BackendUnknownRecord>): WorkOrderListResult {
  return mapList(page, mapWorkOrderDto);
}

export function mapSpaceList(page?: BackendApiPage<BackendUnknownRecord>): SpaceListResult {
  return mapList(page, mapSpaceDto);
}

export function mapSpaceMemberList(page?: BackendApiPage<BackendUnknownRecord>): SpaceMemberListResult {
  return mapList(page, mapSpaceMemberDto);
}
