import type { DomainError } from './identityService';

/**
 * 公开群准入失败（`non_public_participant`）到领域错误的提取器。
 *
 * 只读取后端 409 约定的 `BackendRequestError.data.data.error_code` 与可选的
 * `details.blocking_bot_ids`，不解析错误文案、不发目录查询、不猜测缺失值。
 * 非该契约（含普通群版本冲突）一律返回 `undefined`，由调用方沿用原有 409 处理。
 */

const PUBLIC_ADMISSION_ERROR_CODE = 'non_public_participant';
const DOMAIN_ERROR_CODE = 'NON_PUBLIC_PARTICIPANT';
const FRIENDLY_MESSAGE = '有 Bot 暂不能在公开群中使用，请联系 Bot Owner 检查公开群授权。';

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null ? (value as Record<string, unknown>) : undefined;
}

/** 只保留非空字符串，去首尾空白并按出现顺序去重。 */
function normalizeBlockingBotIds(value: unknown, addedId?: string): string[] {
  if (!Array.isArray(value)) return [];
  const ids: string[] = [];
  for (const item of value) {
    if (typeof item !== 'string') continue;
    const id = item.trim();
    if (!id || ids.includes(id)) continue;
    if (addedId !== undefined && id !== addedId) continue;
    ids.push(id);
  }
  return ids;
}

/**
 * @param err 捕获到的错误；只认 `{ status?: 409, data: { data: { error_code, details } } }` 形状。
 * @param addedId 增员场景传入本次新增的 actorId，仅保留与之匹配的阻断 Bot。
 */
export function publicGroupError(err: unknown, addedId?: string): DomainError | undefined {
  const error = asRecord(err);
  if (!error) return undefined;
  // 非 409 的错误即使带同名 code 也不当作准入拒绝（无 status 的测试桩仍按契约解析）。
  if (typeof error.status === 'number' && error.status !== 409) return undefined;
  const envelope = asRecord(error.data);
  const payload = asRecord(envelope?.data);
  if (!payload || payload.error_code !== PUBLIC_ADMISSION_ERROR_CODE) return undefined;
  const details = asRecord(payload.details);
  return {
    code: DOMAIN_ERROR_CODE,
    friendlyMessage: FRIENDLY_MESSAGE,
    canRetry: false,
    blockingBotIds: normalizeBlockingBotIds(details?.blocking_bot_ids, addedId),
  };
}
