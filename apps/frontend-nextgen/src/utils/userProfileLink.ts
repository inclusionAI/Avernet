/**
 * 员工信息页链接。
 *
 * 创建人/更新人展示花名的同时，保留工号跳转到员工信息页。URL 属于部署形态
 * 能力：Open Core 的 `getUserProfileUrl` 返回 null（纯文本降级），internal
 * overlay 注入公司员工信息页地址。空工号或能力不可用时返回 undefined。
 */
import { getCapabilities } from '@/capabilities';

export function userProfileUrl(workNo: string | null | undefined): string | undefined {
  const normalized = typeof workNo === 'string' ? workNo.trim() : '';
  if (!normalized) return undefined;
  const result = getCapabilities().getUserProfileUrl(normalized);
  return result.status === 'available' ? result.value ?? undefined : undefined;
}
