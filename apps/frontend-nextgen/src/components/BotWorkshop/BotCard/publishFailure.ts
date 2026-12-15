/**
 * Service Bot 发布失败原因展示模型。
 *
 * 后端 ServiceDeployment.failure 已经过 publish_failure.py::project_failure
 * 的 action/stage/workflow_id 当前性校验；前端仍做一次防御性复核，并统一用
 * 错误码映射的固定安全文案覆盖 message，绝不回显快照中的历史原文。
 */

import type {
  PublishDeviceFailure,
  PublishFailure,
  PublishFailureAction,
  PublishFailureStage,
  PublishFailureStep,
  ServicePublication,
} from '@/domain/botEditor';

interface FailureGuide {
  title: string;
  suggestion: string;
}

/** 与后端 publish_failure.py::_MESSAGES 对齐的固定安全文案。 */
const SAFE_MESSAGES: Record<string, string> = {
  BACKUP_FAILED: '重启前备份失败，原实例未被替换。',
  BUILD_FAILED: '构建失败，详细原因不可用。',
  DEPLOYMENT_FAILED: '部署失败，详细原因不可用。',
  HOOK_FAILED: '实例启动钩子执行失败。',
  TIMEOUT: '操作超时，详细原因不可用。',
  CONFIGURATION_INVALID: '引擎配置无效或不受支持。',
  FILE_SYNC_FAILED: '发布文件同步失败。',
  PERMISSION_DENIED: '操作被文件系统权限拒绝。',
  NOT_EXECUTED: '该实例因发布更早失败而未被处理。',
  SERVICE_ARTIFACT_LAYOUT_EVIDENCE_UNAVAILABLE: '无法获取引擎文件系统目录结构。',
  SERVICE_ARTIFACT_LAYOUT_EVIDENCE_INVALID: '引擎文件系统目录结构不合法。',
  SERVICE_ARTIFACT_CENTER_STORE_NOT_READY: '已发布的技能尚未就绪，无法部署。',
  SERVICE_ARTIFACT_SNAPSHOT_INVALID: '发布产物快照无效。',
  SERVICE_ARTIFACT_CLI_DELIVERY_IN_PROGRESS: 'CLI 安装或卸载进行中，请等待完成后再重新构建。',
  SERVICE_ARTIFACT_CAPABILITY_CHANGED: '构建期间引擎部署能力发生变化。',
};

const FAILURE_GUIDES: Record<string, FailureGuide> = {
  BACKUP_FAILED: {
    title: '重启前备份失败',
    suggestion: '请确认目标实例可正常访问后重试；若持续失败，请联系平台管理员检查实例备份能力。',
  },
  BUILD_FAILED: {
    title: '构建失败',
    suggestion: '请查看构建日志中的依赖、编译或产物打包错误，修复后重新发布。',
  },
  DEPLOYMENT_FAILED: {
    title: '部署失败',
    suggestion: '请检查目标环境是否可用、实例是否在线，修复后重试；如仍失败请提供错误码联系管理员。',
  },
  HOOK_FAILED: {
    title: '启动钩子执行失败',
    suggestion: '请检查 Bot 的启动配置与启动脚本，修复后重新发布。',
  },
  TIMEOUT: {
    title: '发布超时',
    suggestion: '请确认依赖下载与目标环境网络状况后重试；若长时间无响应请联系管理员。',
  },
  CONFIGURATION_INVALID: {
    title: '引擎配置无效',
    suggestion: '请检查 Bot 的引擎配置项（模型、运行参数等）是否符合要求，修正后重新发布。',
  },
  FILE_SYNC_FAILED: {
    title: '发布文件同步失败',
    suggestion: '请检查源文件与目标实例的连通性和权限，修复后重试。',
  },
  PERMISSION_DENIED: {
    title: '文件权限不足',
    suggestion: '请确认运行账号对目标目录具备读写权限，修复后重试。',
  },
  NOT_EXECUTED: {
    title: '实例未执行发布',
    suggestion: '该实例因前置失败被跳过；请先修复首个失败实例或错误后重试。',
  },
  SERVICE_ARTIFACT_LAYOUT_EVIDENCE_UNAVAILABLE: {
    title: '无法获取引擎目录结构',
    suggestion: '请确认目标引擎实例可访问后重试；若持续失败请联系平台管理员。',
  },
  SERVICE_ARTIFACT_LAYOUT_EVIDENCE_INVALID: {
    title: '引擎目录结构不合法',
    suggestion: '请检查 Bot 的引擎安装与目录配置，修复后重新发布。',
  },
  SERVICE_ARTIFACT_CENTER_STORE_NOT_READY: {
    title: '技能产物尚未就绪',
    suggestion: '请等待技能产物发布完成后重试；若长时间未就绪请联系管理员。',
  },
  SERVICE_ARTIFACT_SNAPSHOT_INVALID: {
    title: '发布产物快照无效',
    suggestion: '请重新触发发布；若持续失败请提供错误码联系管理员。',
  },
  SERVICE_ARTIFACT_CLI_DELIVERY_IN_PROGRESS: {
    title: 'CLI 安装或卸载进行中',
    suggestion: '请等待当前 CLI 操作完成后再重新发布。',
  },
  SERVICE_ARTIFACT_CAPABILITY_CHANGED: {
    title: '引擎部署能力发生变化',
    suggestion: '请刷新页面确认引擎能力后重试；若持续失败请联系管理员。',
  },
};

const KNOWN_FAILURE_CODES = new Set(Object.keys(SAFE_MESSAGES));
const VALID_STEPS = new Set<PublishFailureStep>(['build', 'deploy', 'start', 'unknown']);
const VALID_STAGES = new Set<PublishFailureStage>(['verify', 'online', 'unknown']);
const VALID_ACTIONS = new Set<PublishFailureAction>(['publish_staging', 'publish_online', 'restart_publish']);

const STEP_LABELS: Record<PublishFailureStep, string> = {
  build: '构建阶段',
  deploy: '部署阶段',
  start: '启动阶段',
  unknown: '未知阶段',
};

const STAGE_LABELS: Record<PublishFailureStage, string> = {
  verify: '预发环境',
  online: '线上环境',
  unknown: '未知环境',
};

const ACTION_LABELS: Record<PublishFailureAction, string> = {
  publish_staging: '提交试运行',
  publish_online: '提交正式运行',
  restart_publish: '重启发布',
};

const EXECUTION_LABELS: Record<PublishDeviceFailure['execution'], string> = {
  executed: '已执行',
  not_executed: '未执行',
  unknown: '未知',
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function asText(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value : undefined;
}

function isKnownCode(value: unknown): value is string {
  return typeof value === 'string' && KNOWN_FAILURE_CODES.has(value);
}

function isStep(value: unknown): value is PublishFailureStep {
  return typeof value === 'string' && VALID_STEPS.has(value as PublishFailureStep);
}

function isStage(value: unknown): value is PublishFailureStage {
  return typeof value === 'string' && VALID_STAGES.has(value as PublishFailureStage);
}

function isAction(value: unknown): value is PublishFailureAction {
  return typeof value === 'string' && VALID_ACTIONS.has(value as PublishFailureAction);
}

function safeMessageFor(code: string, sourceStatus?: string): string {
  return (
    SAFE_MESSAGES[code] ?? (sourceStatus === 'building' ? SAFE_MESSAGES.BUILD_FAILED : SAFE_MESSAGES.DEPLOYMENT_FAILED)
  );
}

interface CurrentFailureContext {
  action: PublishFailureAction;
  stage: PublishFailureStage;
}

/** 复现后端 publish_failure.py::_context 的当前阶段推导。 */
function deriveCurrentContext(ext: Record<string, unknown>, workflowId: string | null): CurrentFailureContext {
  const sourceStatus = asText(ext.source_status);
  const stage: PublishFailureStage =
    sourceStatus === 'online_pub' || sourceStatus === 'success'
      ? 'online'
      : sourceStatus === 'building' ||
        sourceStatus === 'built' ||
        sourceStatus === 'validate_pub' ||
        sourceStatus === 'validating'
      ? 'verify'
      : 'unknown';
  const restart = asRecord(ext.restart) ?? {};
  const restartId = restart[stage];
  const isRestart =
    sourceStatus === 'success' ||
    sourceStatus === 'validating' ||
    (workflowId !== null && restartId !== undefined && restartId !== null && String(restartId) === workflowId);
  return {
    action: isRestart ? 'restart_publish' : stage === 'online' ? 'publish_online' : 'publish_staging',
    stage,
  };
}

/** 复现后端 project_failure 的 action/stage/workflow_id 当前性校验。 */
export function isCurrentFailureSnapshot(
  ext: Record<string, unknown>,
  action: PublishFailureAction,
  stage: PublishFailureStage,
  workflowId: string | null,
): boolean {
  const context = deriveCurrentContext(ext, workflowId);
  if (action !== context.action || stage !== context.stage) return false;
  if (workflowId === null) return true;
  const key = action === 'restart_publish' ? 'restart' : 'publish';
  const ids = asRecord(ext[key]) ?? {};
  const currentId = ids[stage];
  return currentId !== undefined && currentId !== null && String(currentId) === workflowId;
}

function normalizeDevice(raw: Record<string, unknown>): PublishDeviceFailure | null {
  const code = asText(raw.code);
  if (!code || !KNOWN_FAILURE_CODES.has(code)) return null;
  const execution = raw.execution === 'executed' || raw.execution === 'not_executed' ? raw.execution : 'unknown';
  return {
    instanceId: asText(raw.instance_id) ?? 'unknown',
    code,
    message: '',
    execution,
    exitCode: typeof raw.exit_code === 'number' && raw.exit_code >= 0 ? raw.exit_code : null,
  };
}

function isCompleteRawSnapshot(raw: Record<string, unknown>): boolean {
  return Boolean(
    isKnownCode(raw.code) && isStep(raw.step) && isAction(raw.action) && isStage(raw.stage) && asText(raw.occurred_at),
  );
}

function normalizeRawFailure(raw: Record<string, unknown>, sourceStatus?: string): PublishFailure | null {
  const code = asText(raw.code);
  if (!code || !KNOWN_FAILURE_CODES.has(code)) return null;
  const devices: PublishDeviceFailure[] = [];
  if (raw.devices !== undefined && raw.devices !== null) {
    if (!Array.isArray(raw.devices)) return null;
    for (const item of raw.devices) {
      const record = asRecord(item);
      const device = record ? normalizeDevice(record) : null;
      if (!device) return null;
      devices.push({ ...device, message: safeMessageFor(device.code, sourceStatus) });
    }
  }
  return {
    code,
    message: safeMessageFor(code, sourceStatus),
    step: raw.step as PublishFailureStep,
    action: raw.action as PublishFailureAction,
    stage: raw.stage as PublishFailureStage,
    occurredAt: asText(raw.occurred_at) ?? '',
    workflowId: asText(raw.workflow_id) ?? null,
    operationId: asText(raw.operation_id) ?? null,
    failedCount: typeof raw.failed_count === 'number' && raw.failed_count >= 0 ? raw.failed_count : devices.length,
    devices,
  };
}

function normalizeProjectedFailure(failure: PublishFailure, sourceStatus?: string): PublishFailure | null {
  if (!isKnownCode(failure.code) || !isStep(failure.step) || !isAction(failure.action) || !isStage(failure.stage)) {
    return null;
  }
  if (!asText(failure.occurredAt)) return null;
  const devices = failure.devices ?? [];
  if (devices.some((device) => !isKnownCode(device.code))) return null;
  return {
    ...failure,
    message: safeMessageFor(failure.code, sourceStatus),
    devices: devices.map((device) => ({ ...device, message: safeMessageFor(device.code, sourceStatus) })),
  };
}

/**
 * 解析可展示的当前失败摘要。
 * 优先消费后端已投影的 deployment.failure；若存在原始 ext.failure，则必须通过
 * 与后端一致的当前性校验，否则返回 null（不展示陈旧/跨阶段/跨工作流快照）。
 */
export function resolvePublicationFailure(
  publication: Pick<ServicePublication, 'deployment' | 'ext'>,
): PublishFailure | null {
  const ext = asRecord(publication.ext);
  const deployment = publication.deployment;

  // deployment.failure 由后端 project_failure 投影，是当前性的权威结果。
  if (deployment && deployment.failure !== undefined) {
    if (!deployment.failure) return null;
    const sourceStatus = ext ? asText(ext.source_status) : undefined;
    // 若响应同时暴露当前性输入，再做一次防御性复核。
    if (ext && sourceStatus !== undefined) {
      const workflowId = asText(deployment.failure.workflowId) ?? null;
      if (!isCurrentFailureSnapshot(ext, deployment.failure.action, deployment.failure.stage, workflowId)) return null;
    }
    return normalizeProjectedFailure(deployment.failure, sourceStatus);
  }

  // 兼容旧响应：只暴露原始 ext.failure 时，必须先通过当前性校验。
  const raw = asRecord(ext?.failure);
  if (!ext || !raw || !isCompleteRawSnapshot(raw)) return null;
  const workflowId = asText(raw.workflow_id) ?? null;
  if (
    !isCurrentFailureSnapshot(ext, raw.action as PublishFailureAction, raw.stage as PublishFailureStage, workflowId)
  ) {
    return null;
  }
  return normalizeRawFailure(raw, asText(ext.source_status));
}

export function failureCodeTitle(code: string): string {
  return FAILURE_GUIDES[code]?.title ?? '发布失败';
}

export interface PublishFailureView {
  code: string;
  title: string;
  suggestion: string;
  safeMessage: string;
  stepLabel: string;
  stageLabel: string;
  actionLabel: string;
  occurredAtLabel: string;
  failedCount: number;
  workflowId: string;
  operationId: string;
  devices: Array<{
    instanceId: string;
    title: string;
    code: string;
    message: string;
    executionLabel: string;
    exitCode: string;
  }>;
}

function formatTime(value: string): string {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', { hour12: false });
}

/** 转换为组件可直接渲染的视图模型；不回显 failure.message 原始文案。 */
export function describePublishFailure(failure: PublishFailure): PublishFailureView {
  const guide = FAILURE_GUIDES[failure.code];
  return {
    code: failure.code,
    title: guide?.title ?? '发布失败',
    suggestion: guide?.suggestion ?? '请点击「重试」；若仍失败，请记录错误码并联系管理员排查。',
    safeMessage: SAFE_MESSAGES[failure.code] ?? '发布失败，详细原因不可用。',
    stepLabel: STEP_LABELS[failure.step],
    stageLabel: STAGE_LABELS[failure.stage],
    actionLabel: ACTION_LABELS[failure.action] ?? '发布',
    occurredAtLabel: formatTime(failure.occurredAt),
    failedCount: failure.failedCount,
    workflowId: failure.workflowId ?? '-',
    operationId: failure.operationId ?? '-',
    devices: (failure.devices ?? []).map((device) => ({
      instanceId: device.instanceId,
      title: failureCodeTitle(device.code),
      code: device.code,
      message: SAFE_MESSAGES[device.code] ?? '实例发布失败，详细原因不可用。',
      executionLabel: EXECUTION_LABELS[device.execution] ?? '未知',
      exitCode: typeof device.exitCode === 'number' ? String(device.exitCode) : '-',
    })),
  };
}
