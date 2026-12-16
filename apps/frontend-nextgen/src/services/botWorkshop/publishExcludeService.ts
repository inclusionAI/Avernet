/**
 * publishExcludeService — 发布文件排除（build-ignore）I/O 编排（Controller 薄封装）
 *
 * 五层分层（TC-G002）要求 Hook 不直接触达 API Controller：本模块把两条通路的
 * 规则读写收敛到 Service 层——
 *  - 读（GET 首包）：内部 ops 路由 /api/service-bot/publish/ops/build-ignore
 *    （ServiceBotOpsEnvelope 方言，HTTP 200 + success=false 也是业务失败）；
 *  - 写（单条增删）：OpenAPI POST /openapi/v1/bots/{bot_id}/build-ignore
 *    （BackendApiEnvelope 方言）。本次交付没有 OpenAPI GET，不虚构（接入文档 §1）。
 *
 * 错误语义（接入文档 §6）：
 *  - 409 业务拒绝（invalid_ignore_path / required_build_path / concurrent_update /
 *    ignore_rules_too_large / not_service_bot）优先透传服务端信封 message；
 *  - failed 不自动重试、不自动补偿写，由用户在弹窗上手动重试；
 *  - 全部 suppressErrorNotification：错误收纳为一次中文文案由 Hook state 承载、组件层渲染。
 *
 * 规则键空间：paths 一律经 normalizeServerIgnorePath + toRuleKey 归一为发布根相对
 * 形态（workspace/ 前缀），见 ./buildIgnorePaths。
 */
import { BackendRequestError } from '../backendApi/httpClient';
import { botBuildIgnoreController } from '../backendApi/bots/botBuildIgnoreController';
import { serviceBotOpsController } from '../backendApi/bots/serviceBotOpsController';
import { botFileCountController } from '../backendApi/bots/botFileCountController';
import type { BotBuildIgnoreData } from '../backendApi/bots/botBuildIgnoreController';
import type { BotFileCountInstance } from '../backendApi/bots/botFileCountController';
import { isEnvelopeFailure } from '../backendApi/types';
import { extractFriendlyErrorMessage } from '@/utils/requestErrorHandler';
import {
  isValidIgnoreRulePath,
  normalizeServerIgnorePath,
  toRuleKey,
} from './buildIgnorePaths';

const FETCH_RULES_FALLBACK = '查询排除规则失败，请重试';
const POST_RULE_FALLBACK = '排除规则保存失败，请重试';
const COUNT_FALLBACK = '目录文件数统计失败，请重试';

/** 规则快照（规则键空间）：GET 首包与每条 POST 响应共用同一形态。 */
export interface BuildIgnoreSnapshot {
  /** 归一后的完整规则集合（权威，整表替换） */
  paths: string[];
  /** 配置修订号（无配置/旧后端缺省为 0） */
  revision: number;
  /** 后端按 Bot 当前引擎解析的引擎类型（首包返回，优先于页面态） */
  engineType?: string;
  defaultExcludes?: string[];
}

/** 把后端返回的 build-ignore data 归一为规则键空间快照。 */
function toSnapshot(data: BotBuildIgnoreData): BuildIgnoreSnapshot {
  const paths = (Array.isArray(data.paths) ? data.paths : [])
    .map((path) => toRuleKey(normalizeServerIgnorePath(path)))
    .filter((path) => path !== '');
  return {
    paths,
    revision: typeof data.revision === 'number' ? data.revision : 0,
    engineType: typeof data.engine_type === 'string' ? data.engine_type : undefined,
    ...(Array.isArray(data.default_excludes)
      ? { defaultExcludes: data.default_excludes.filter((rule): rule is string => typeof rule === 'string') }
      : {}),
  };
}

/** 单条写请求参数（path 为规则键形态）。 */
export interface BuildIgnoreWriteRequest {
  botId: string;
  /** OpenAPI 写寻址可选；协作/委托场景与 owner_id 同源语义 */
  entityId?: string;
  ownerId?: string;
  operation: 'add' | 'remove';
  /** 发布物相对路径（workspace/ 前缀形态） */
  path: string;
}

/**
 * GET 首包：读取目标 Bot 的构建排除规则。
 *  - HTTP 200 + success=false / data 缺失 → 业务失败，throw（message 透传）；
 *  - 传输层异常（含网关 4xx/5xx）→ extractFriendlyErrorMessage 兜底。
 */
export async function fetchBuildIgnoreRules(botId: string, entityId: string): Promise<BuildIgnoreSnapshot> {
  try {
    const response = await serviceBotOpsController.getBuildIgnoreRules(botId, entityId);
    if (!response.success || !response.data) {
      throw new Error(response.message?.trim() || FETCH_RULES_FALLBACK);
    }
    return toSnapshot(response.data);
  } catch (cause) {
    // 业务失败（上面显式 throw 的 Error，含后端 message）原样上抛；
    // 传输层异常（BackendRequestError：HTTP 4xx/5xx/网络）收敛为一次友好文案。
    if (cause instanceof BackendRequestError) {
      throw new Error(extractFriendlyErrorMessage(cause, FETCH_RULES_FALLBACK));
    }
    throw cause;
  }
}

/** 写请求错误 → 一次友好中文文案（409 优先透传服务端信封 message，口径同 mapResetToDraftError）。 */
function mapBuildIgnoreWriteError(cause: unknown): Error {
  if (cause instanceof BackendRequestError && typeof cause.status === 'number') {
    const envelope = cause.data as { message?: unknown } | undefined;
    const serverMessage = typeof envelope?.message === 'string' ? envelope.message.trim() : '';
    switch (cause.status) {
      case 403:
        return new Error('当前身份无操作权限，请确认登录态与协作权限。');
      case 404:
        return new Error('Bot 不存在或当前身份无法访问，请刷新列表后重试。');
      case 409:
        // 业务拒绝（含 concurrent_update / required_build_path 等）：透传后端 message
        return new Error(serverMessage || '规则保存被拒绝，请调整后重试。');
      case 422:
        return new Error('请求参数异常，请刷新后重试。');
    }
  }
  return new Error(extractFriendlyErrorMessage(cause, POST_RULE_FALLBACK));
}

/**
 * 单条增删：POST build-ignore，成功返回最新权威快照（paths 整表替换，接入文档 §5）。
 * changed=false（幂等：重复 add / remove 不存在）仍算成功，不视为失败。
 * 失败 throw（不经此层重试），由保存链 Hook 中断处理。
 */
export async function postBuildIgnoreOperation(request: BuildIgnoreWriteRequest): Promise<BuildIgnoreSnapshot> {
  if (!isValidIgnoreRulePath(request.path)) {
    // 防御性前置：树勾选源头的键空间已归一，这里只拦手工异常形态
    throw new Error('无效的排除路径，请使用发布物相对路径。');
  }
  let response: Awaited<ReturnType<typeof botBuildIgnoreController.updateBuildIgnore>>;
  try {
    response = await botBuildIgnoreController.updateBuildIgnore(
      request.botId,
      { operation: request.operation, path: request.path },
      { entity_id: request.entityId, owner_id: request.ownerId },
    );
  } catch (cause) {
    throw mapBuildIgnoreWriteError(cause);
  }
  if (isEnvelopeFailure(response) || !response.data) {
    throw new Error(response.message?.trim() || POST_RULE_FALLBACK);
  }
  return toSnapshot(response.data);
}

/** 目录 raw 计数的逐实例结果（count=null 表示该实例失败；partial 为扫描预算耗尽的下界）。 */
export interface RawDirectoryCountInstance {
  count: number | null;
  partial: boolean;
  errorCode?: string;
}

/**
 * 目录 raw 计数结果：
 *  - counts：响应 data 存在（至少一个实例可判读），成功实例计数/失败明细进 instances；
 *  - failed：前置失败 / 信封失败 / 传输异常 / 实例全失败（instances 为空集语义）。
 * 多实例为副本：数量不累加，由 UI 逐实例展示（同口径见 file-count 展示规则）。
 */
export type RawDirectoryCount =
  | { kind: 'counts'; instances: RawDirectoryCountInstance[]; requestId?: string }
  | { kind: 'failed'; errorText: string; httpStatus?: number };

/** 单实例响应 → 归一实例行（完整性判定口径对齐 trialPublishPreflight.toRow）。 */
function toCountInstance(instance: BotFileCountInstance): RawDirectoryCountInstance | null {
  if (instance.status !== 'success') {
    return { count: null, partial: false, errorCode: instance.error_code };
  }
  const count = typeof instance.file_count === 'number' ? instance.file_count : null;
  if (count === null) return { count: null, partial: false, errorCode: instance.error_code };
  // 完整性字段对缺失（旧形态）：计数不可信，不展示为确定数量（README2 契约）
  if (instance.complete === undefined && instance.timed_out === undefined) return null;
  return { count, partial: instance.complete === false && instance.timed_out === true };
}

/**
 * 行级目录文件数（raw 口径：包含已配置为发布排除的文件，帮用户找大目录——
 * 后端约定见老版 PublishExcludeModal 注释；拿 effective 数走试运行预检）。
 */
export async function fetchDirectoryRawFileCount(params: {
  botId: string;
  ownerId?: string;
  /** 目录规则键（workspace/ 前缀形态），与预检根 path 同键空间 */
  rulePath: string;
}): Promise<RawDirectoryCount> {
  let response: Awaited<ReturnType<typeof botFileCountController.getBotFileCount>>;
  try {
    response = await botFileCountController.getBotFileCount(params.botId, {
      owner_id: params.ownerId,
      path: params.rulePath,
      stage: 'draft',
      count_mode: 'raw',
      timeout_seconds: 5,
    });
  } catch (cause) {
    const httpStatus = cause instanceof BackendRequestError ? cause.status : undefined;
    return { kind: 'failed', errorText: extractFriendlyErrorMessage(cause, COUNT_FALLBACK), httpStatus };
  }
  const data = !isEnvelopeFailure(response) && response.data ? response.data : null;
  if (!data) {
    return { kind: 'failed', errorText: response.message?.trim() || COUNT_FALLBACK };
  }
  const results = Array.isArray(data.results) ? data.results : [];
  if (results.length === 0) {
    return { kind: 'failed', errorText: '当前没有可统计的运行实例，请重试' };
  }
  const rawInstances = results
    .map(toCountInstance)
    .filter((instance): instance is RawDirectoryCountInstance => instance !== null);
  // 全部实例不可判读（全失败/全旧形态）→ 整行失败
  if (rawInstances.length === 0) {
    return { kind: 'failed', errorText: '统计数据不可用，请确认运行环境版本' };
  }
  return {
    kind: 'counts',
    instances: rawInstances,
    requestId: data.request_id,
  };
}
