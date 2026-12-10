/**
 * trialPublishPreflight — 服务 Bot 试运行发布文件数预检归一（纯逻辑，无 I/O）
 *
 * 把 OpenAPI `/openapi/v1/bots/{bot_id}/file-count`（count_mode=effective）的预检
 * 结果归一为四种结局，供提交试运行（publish_staging）前的发布门消费：
 *  - direct-publish：全部实例完整且 ≤ 阈值 → 自动提交；
 *  - remind：任一实例超阈值 / partial / 行 invalid / 失败行存在 → 提醒，由用户决定;
 *  - failed：前置失败或无任何可信数行 → 阻断提交（取消/重试/重启）;
 *  - not-deployed：两条正交降级支线 —— ① HTTP 404（新 OpenAPI 入口不存在，
 *    后端 < REL20261210）；② 全部 success 实例缺 complete/timed_out（该 Bot
 *    引擎实例未升级到新统计形态）。两支线都静默降级直发 + console.warn。
 *
 * 判废原则（与 oc-web 同能力 change 对齐，勿回退）：
 *  - 新引擎 success 必返 complete/timed_out 字段对；「全部缺失」= 未升级降级，
 *    「混杂缺失」= 缺字段行判 invalid 进提醒，绝不静默放行不可信数据。
 *  - partial（complete=false 且 timed_out=true）的 count 是已统计下界，
 *    下界 ≤ 阈值并入确认弹窗（文案注明部分结果，点确认才提交）；
 *    下界 > 阈值才提醒；失败行绝不产出数字（无 0 兜底）。
 */
import type { BotFileCountData, BotFileCountInstance } from '@/services/backendApi/bots/botFileCountController';
import { extractFriendlyErrorMessage } from '@/utils/requestErrorHandler';

/**
 * 提醒阈值（需求变更 2026-12-10：3000 → 6000，双端对齐）：单实例文件数超过
 * 该值才需要用户确认「发布目录文件数量较多」。多实例口径 = 取最大单实例计数
 *（各实例 workspace 互为副本，相加会重复计数；发布打包按单实例工作区）；
 * partial 下界 ≤ 阈值并入确认弹窗（风险由用户点击确认兜住）；invalid/failed 行仍不受豁免。
 */
export const TRIAL_FILE_WARNING_THRESHOLD = 6000;
/** 发布资源根目录（构建打包的 workspace 根，与构建排除规则同名根） */
export const PUBLISH_RESOURCE_ROOT_DIR = 'workspace';

/** 提醒态逐实例展示行 */
export interface TrialPreflightRow {
  instanceId: string;
  /** complete=完整扫描；partial=扫描预算耗尽的部分结果；invalid=不可信形态行；failed=失败/超时行 */
  kind: 'complete' | 'partial' | 'invalid' | 'failed';
  /** 不可信/失败行为 null；partial 为已统计下界 */
  count: number | null;
  /** 总数中的本地 Skills 子集（不得再相加；仅计行有意义） */
  skillsLocalFileCount: number | null;
  provider: 'baas' | 'arca';
}

export type TrialPreflightOutcome =
  | { kind: 'direct-publish'; rows: TrialPreflightRow[] }
  | { kind: 'remind'; rows: TrialPreflightRow[] }
  | { kind: 'failed'; errorText: string }
  | {
      kind: 'not-deployed';
      /** openapi-route-missing=新入口不存在（HTTP 404）；legacy-engine-stat=该 Bot 引擎统计形态未升级 */
      reason: 'openapi-route-missing' | 'legacy-engine-stat';
    };

/** 归一输入：HTTP 2xx 信封数据（可能为 null=信封失败）或请求抛错，二选一 */
export interface TrialPreflightInput {
  data?: BotFileCountData | null;
  /** 信封失败时的后端 message（映射为 failed 文案） */
  message?: string;
  error?: unknown;
}

const FALLBACK_ERROR_TEXT = '暂时无法获取文件数量，请重试';

function toRow(instance: BotFileCountInstance): TrialPreflightRow | null {
  if (instance.status !== 'success') {
    return {
      instanceId: instance.instance_id,
      kind: 'failed',
      count: null,
      skillsLocalFileCount: null,
      provider: instance.provider,
    };
  }
  const count = instance.file_count;
  if (count === null || count === undefined) {
    // success 却无计数 = 不可信形态（禁止伪装成 0）
    return {
      instanceId: instance.instance_id,
      kind: 'invalid',
      count: null,
      skillsLocalFileCount: null,
      provider: instance.provider,
    };
  }
  const complete = instance.complete;
  const timedOut = instance.timed_out;
  // 完整性字段对齐全缺失 = 旧统计形态；但「是否全部缺失」由调用方按批判定（见下方），
  // 行级先按 invalid 暂记，全缺场景整批走 not-deployed 不落到这里。
  if (complete === undefined || timedOut === undefined) {
    return {
      instanceId: instance.instance_id,
      kind: 'invalid',
      count,
      skillsLocalFileCount: instance.skills_local_file_count ?? null,
      provider: instance.provider,
    };
  }
  if (complete === true && timedOut === false) {
    return {
      instanceId: instance.instance_id,
      kind: 'complete',
      count,
      skillsLocalFileCount: instance.skills_local_file_count ?? null,
      provider: instance.provider,
    };
  }
  if (complete === false && timedOut === true) {
    return {
      instanceId: instance.instance_id,
      kind: 'partial',
      count,
      skillsLocalFileCount: instance.skills_local_file_count ?? null,
      provider: instance.provider,
    };
  }
  // 非法组合（如 complete=true 且 timed_out=true）/Boolean 假值等异常形态 → 行 invalid
  return {
    instanceId: instance.instance_id,
    kind: 'invalid',
    count,
    skillsLocalFileCount: instance.skills_local_file_count ?? null,
    provider: instance.provider,
  };
}

/** 归一预检结果 → 四结局之一 */
export function normalizeTrialPublishPreflight(
  input: TrialPreflightInput,
  threshold: number = TRIAL_FILE_WARNING_THRESHOLD,
): TrialPreflightOutcome {
  // 请求抛错：404 = 新 OpenAPI 入口未部署 → 静默降级支线①
  if (input.error !== undefined) {
    const status = (input.error as { status?: number } | null)?.status;
    if (status === 404) return { kind: 'not-deployed', reason: 'openapi-route-missing' };
    return { kind: 'failed', errorText: extractFriendlyErrorMessage(input.error, FALLBACK_ERROR_TEXT) };
  }
  const data = input.data ?? null;
  if (!data) return { kind: 'failed', errorText: input.message || FALLBACK_ERROR_TEXT };
  const results = Array.isArray(data.results) ? data.results : [];
  if (results.length === 0) return { kind: 'failed', errorText: '当前没有可统计的运行实例，请重试' };

  const successInstances = results.filter((r) => r.status === 'success');
  const anySuccess = successInstances.length > 0;
  // 降级支线②：全部 success 实例缺完整性字段对 = 该 Bot 引擎统计形态未升级
  const allLegacyShape =
    anySuccess &&
    successInstances.every((r) => r.complete === undefined && r.timed_out === undefined);
  if (allLegacyShape) return { kind: 'not-deployed', reason: 'legacy-engine-stat' };

  const rows = results.map(toRow).filter((row): row is TrialPreflightRow => row !== null);
  const countable = rows.filter((row) => row.kind === 'complete' || row.kind === 'partial');
  // 无任何可信数行（实例全失败/success 全无计数）→ 整体失败
  if (countable.length === 0) {
    return { kind: 'failed', errorText: '统计数据不可用，请重试' };
  }
  // 警报规则（拍板 2026-12-12）：invalid / failed 行（数字不可信或统计失败）
  // 不受阈值豁免，仍触发提醒；partial 行只按已统计下界参与阈值判断——
  // 下界 ≤ 阈值并入 direct-publish（确认弹窗文案注明部分结果，点确认才提交，
  // 风险由确认弹窗兜住），下界 > 阈值才提醒
  const alarmed = rows.some(
    (row) => row.kind === 'invalid' || row.kind === 'failed' || row.count === null || row.count > threshold,
  );
  return alarmed ? { kind: 'remind', rows } : { kind: 'direct-publish', rows };
}
