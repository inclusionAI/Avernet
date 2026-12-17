/**
 * 协作权限页加载范围：由当前工作身份决定页面实际需要请求哪些数据源。
 * 页面展示早已按工作身份收敛（用户身份只渲染身份卡、Bot 身份只渲染命中的 1 张卡），
 * 请求面沿用同一条可见性规则，避免为不渲染的 Bot 付出 mine 之外的 N+1 读取。
 */
export type CollaborationPrivacyLoadScope =
  /** 用户身份(或工作身份尚未选定)：只解析当前用户，不请求 Bot 列表与其画像公开配置。 */
  | { target: 'currentUser' }
  /**
   * Bot 工作身份：读取 Bot 列表，但只对 botId 命中的 Bot 做部门回显与 BCSFuse config 读取。
   * external=true 表示外部 Bot 通用配置弹窗：对 Bot 可见性按外部合同归一（名称字符串、无审批态）。
   * exactOnly=true 表示目标 ID 来自显式完整 ID 选择（外部 Bot 等）：不再按短 ID 回退匹配。
   */
  | { target: 'activeBot'; botId: string; external?: true; exactOnly?: boolean }
  /**
   * 遗留全量：对列表内所有 Bot 做 hydrate。仅供未显式传 loadScope 的既有调用与全量回归测试使用，
   * 生产入口(useCollaborationPrivacy)必须传 currentUser / activeBot，不得依赖此默认值。
   */
  | { target: 'allBots' };

/** Work 区 Bot 身份 ID 可能携带 `:` 后缀（如 `bot-real-1:900004`），比较前归一到 Bot UUID 部分。 */
export function normalizeBotIdentityId(id: string): string {
  const separator = id.indexOf(':');
  return separator >= 0 ? id.slice(0, separator) : id;
}

/** Bot 列表项与当前工作身份是否指向同一个 Bot。 */
export function matchesBotIdentity(botId: string, identityId: string): boolean {
  return botId === identityId || normalizeBotIdentityId(botId) === normalizeBotIdentityId(identityId);
}

/**
 * 行是否携带创建锚点（完整 ID = `{bot_id}:{entity_id}`）。无锚点的旧平台行才允许短 ID 回退匹配；
 * 外部 Bot 与带 entityId 的平台 Bot 必须精确命中完整 ID。
 */
export function hasBotCreationAnchor(botId: string): boolean {
  return botId.indexOf(':') > 0;
}

/**
 * 从本次身份下已完整收集且按完整 bot_id 去重的实体 Bot 候选中解析唯一目标。
 * - 完整 ID 精确命中优先；
 * - exactOnly 时不做短 ID 回退；
 * - 仅当完整列表中短 ID 匹配唯一、且该行无创建锚点时，才接受旧平台行。
 * 无法唯一确定时返回 undefined（调用方不得发起任何请求）。
 */
export function selectBotCandidate<T extends { bot_id: string }>(
  rows: readonly T[],
  id: string,
  exactOnly = false,
): T | undefined {
  const exact = rows.find((row) => row.bot_id === id);
  const legacy = exactOnly ? [] : rows.filter((row) => matchesBotIdentity(row.bot_id, id));
  return exact ?? (legacy.length === 1 && !hasBotCreationAnchor(legacy[0].bot_id) ? legacy[0] : undefined);
}

/** 由当前工作身份推导加载范围；身份未就绪时按用户身份处理（此时页面只渲染身份卡）。 */
export function resolvePrivacyLoadScope(
  identity: { id: string; kind: 'user' | 'bot' } | null | undefined,
): CollaborationPrivacyLoadScope {
  if (identity?.kind === 'bot') return { target: 'activeBot', botId: identity.id };
  return { target: 'currentUser' };
}

/**
 * BotWorkshop 通用配置弹窗按指定 Bot 的加载范围；external 由外部 Bot 入口显式声明
 * （不按 Bot ID 猜测），运行期按外部合同归一对 Bot 可见性。
 */
export function resolveFixedBotLoadScope(botId: string, external: boolean): CollaborationPrivacyLoadScope {
  // 外部 Bot 不按短 ID 匹配：入口显式声明 external 时只接受完整 ID 精确命中。
  return external
    ? { target: 'activeBot', botId, external: true, exactOnly: true }
    : { target: 'activeBot', botId };
}
