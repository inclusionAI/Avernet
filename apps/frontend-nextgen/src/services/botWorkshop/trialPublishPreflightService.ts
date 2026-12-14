/**
 * trialPublishPreflightService — 试运行发布文件数预检 I/O 编排（Controller 薄封装）
 *
 * 五层分层（TC-G002）要求 Hook 不直接触达 API Controller：本模块把
 * botFileCountController 的预检读（count_mode=effective / stage=draft /
 * path=workspace 发布根）与信封失败判定收敛到 Service 层，Hook 只消费
 * 归一输入（TrialPreflightInput 的 data/message 二元组）。归一逻辑本体
 * 位于 ./trialPublishPreflight（纯逻辑、无 I/O），两模块职责勿混。
 */
import { botFileCountController } from '@/services/backendApi/bots/botFileCountController';
import { isEnvelopeFailure } from '@/services/backendApi/types';
import { PUBLISH_RESOURCE_ROOT_DIR, type TrialPreflightInput } from './trialPublishPreflight';

/** 预检读入参：目标 Bot（协作/委托场景须带 ownerId） */
export interface TrialPublishPreflightRequest {
  id: string;
  ownerId?: string;
}

/**
 * 拉取目标 Bot 的 draft 工作区 effective 文件数（发布预检读），返回归一输入。
 * 传输层异常（含 HTTP 404 新入口未部署）原样抛出——由调用方经
 * normalizeTrialPublishPreflight({ error }) 走 not-deployed/failed 支线。
 */
export async function fetchTrialPublishPreflight(
  bot: TrialPublishPreflightRequest,
): Promise<Pick<TrialPreflightInput, 'data' | 'message'>> {
  const response = await botFileCountController.getBotFileCount(bot.id, {
    owner_id: bot.ownerId,
    path: PUBLISH_RESOURCE_ROOT_DIR,
    stage: 'draft',
    count_mode: 'effective',
    // 单实例扫描预算放宽到 5 秒（后端默认 2 秒），减少大目录超时（2026-12-10）
    timeout_seconds: 5,
  });
  const data = !isEnvelopeFailure(response) && response.data ? response.data : null;
  return { data, message: response.message };
}
