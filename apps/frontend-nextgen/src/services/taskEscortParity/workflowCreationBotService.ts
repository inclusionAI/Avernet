import type { WorkflowCreationBotOption } from '@/domain/taskEscortParity/workflowCreationTypes';
import { normalizeOpenApiUserId } from '@/domain/userIdentity';
import { listBotInventory } from '@/services/backendApi/bots/botController';
import { isEnvelopeSuccess, type BackendUnknownRecord } from '@/services/backendApi/types';
import { mapBotList } from '@/services/botWorkshop/botMapper';

const PAGE_SIZE = 100;
const invalidKey = /[\p{Cc}\p{Cf}\u2028\u2029*?]/u;
const validKey = (value: unknown): value is string =>
  typeof value === 'string' && !!value.trim() && !invalidKey.test(value);
const integer = (value: unknown): value is number => typeof value === 'number' && Number.isSafeInteger(value);

function record(value: unknown): BackendUnknownRecord {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Bot 列表响应无效');
  return value as BackendUnknownRecord;
}

function inCurrentSpace(row: BackendUnknownRecord, spaceId: string): boolean {
  // A null personal space is a supported legacy inventory shape. The API still scopes
  // that row; owner_entity_id is not a space ID and must not be used as one here.
  const nested = (row.space === null || row.space === undefined) ? undefined : record(row.space);
  const ids = [row.space_id, nested?.space_id].map((id) => {
    if (id === null || id === undefined) return undefined;
    // Legacy inventory DTOs allow numeric space IDs; never round an unsafe key.
    if (integer(id) && id > 0) return String(id);
    if (validKey(id)) return id.trim();
    throw new Error('Bot 空间信息无效');
  });
  return ids.every((id) => id === undefined || id === spaceId);
}

function safeReadError(error: unknown): Error {
  const fields = error && typeof error === 'object' ? (error as BackendUnknownRecord) : {};
  if (fields.name === 'AbortError') {
    const cancelled = new Error('Bot 列表读取已取消');
    cancelled.name = 'AbortError';
    return cancelled;
  }
  const status = fields.status;
  if (status === 401) return new Error('登录已失效，请重新登录后重试加载当前空间 Bot');
  if (status === 403) return new Error('无权读取当前空间 Bot，请联系管理员确认权限后重试');
  return new Error('当前空间 Bot 列表读取失败，请重试');
}

/** Return only a complete space-scoped inventory; never substitute global or owned Bots. */
export async function readWorkflowCreationBots(
  spaceId: string,
  userId: string,
  signal: AbortSignal,
): Promise<WorkflowCreationBotOption[]> {
  if (!validKey(spaceId)) throw new Error('请先加载有效的当前空间');
  if (!validKey(userId) || !validKey(normalizeOpenApiUserId(userId))) throw new Error('请先加载有效的当前用户身份');
  const space = spaceId.trim();
  const user = userId.trim();
  const options = new Map<string, WorkflowCreationBotOption>();
  const pages = new Set<string>();
  let received = 0;
  let total: number | undefined;
  let pageSize: number | undefined;
  try {
    for (let page = 1; ; page += 1) {
      signal.throwIfAborted();
      const envelope = record(await listBotInventory({ user_id: user, page, page_size: PAGE_SIZE }, space, signal));
      signal.throwIfAborted();
      if (('code' in envelope || 'success' in envelope) && !isEnvelopeSuccess(envelope)) {
        const code = typeof envelope.code === 'number' ? envelope.code : Number(envelope.code);
        throw Object.assign(new Error('Bot 列表请求失败'), { status: Math.floor(code / 1000) });
      }
      const fields = record(envelope.data);
      if (!Array.isArray(fields.items)) throw new Error('Bot 列表缺少条目');
      const rows = fields.items.map(record);
      if (rows.some((row) => !validKey(row.bot_id))) throw new Error('Bot 列表缺少有效 ID');
      if (fields.page !== undefined && fields.page !== page) throw new Error('Bot 列表页码无效');
      for (const size of [fields.pageSize, fields.page_size]) {
        if (size !== undefined && (!integer(size) || size <= 0 || size > PAGE_SIZE))
          throw new Error('Bot 列表分页大小无效');
      }
      if (fields.pageSize !== undefined && fields.page_size !== undefined && fields.pageSize !== fields.page_size)
        throw new Error('Bot 列表分页大小冲突');
      const size = (fields.pageSize ?? fields.page_size ?? pageSize ?? PAGE_SIZE) as number;
      if ((pageSize !== undefined && size !== pageSize) || rows.length > size)
        throw new Error('Bot 列表分页大小已变化');
      pageSize = size;
      if (fields.total !== undefined) {
        if (!integer(fields.total) || fields.total < 0 || (total !== undefined && fields.total !== total))
          throw new Error('Bot 列表总数无效或已变化');
        total = fields.total;
      } else if (total !== undefined) {
        throw new Error('Bot 列表缺少总数');
      }
      if (fields.hasMore !== undefined && typeof fields.hasMore !== 'boolean') throw new Error('Bot 列表分页状态无效');
      if (total === undefined && fields.hasMore === undefined) throw new Error('Bot 列表缺少分页信息');
      received += rows.length;
      if (total !== undefined && received > total) throw new Error('Bot 列表超出总数');
      const more = total !== undefined ? received < total : fields.hasMore === true;
      if (fields.hasMore !== undefined && fields.hasMore !== more) throw new Error('Bot 列表分页信息冲突');
      if (more && rows.length === 0) throw new Error('Bot 列表分页未前进');
      // Publications may repeat bot_id across pages. Only repeated raw card pages
      // indicate a loop; distinct publications of one Bot are valid progress.
      const fingerprint = JSON.stringify(
        rows
          .map((row) =>
            JSON.stringify([
              row.bot_id,
              row.card_id ?? row.publication_id ?? (row.publish === null || row.publish === undefined ? undefined : record(row.publish).id),
            ]),
          )
          .sort(),
      );
      if (rows.length && pages.has(fingerprint)) throw new Error('Bot 列表分页重复');
      pages.add(fingerprint);
      const scopedRows = rows.filter((row) => inCurrentSpace(row, space));
      const mapped = mapBotList({ items: scopedRows }, user);
      for (const bot of mapped.items) {
        if (bot.runtime.visibleInOpenCore && !options.has(bot.id)) options.set(bot.id, { id: bot.id, name: bot.name });
      }
      if (!more) return [...options.values()];
    }
  } catch (error) {
    if (signal.aborted) throw safeReadError({ name: 'AbortError' });
    throw safeReadError(error);
  }
}
