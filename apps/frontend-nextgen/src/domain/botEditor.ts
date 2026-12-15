export type BotEngineConfig = Record<string, unknown>;

export interface BotEditorSkill {
  id: string;
  name: string;
  description?: string;
  version?: string;
  source?: 'local' | 'teamclaw-market' | 'skillcenter-market' | 'workshop';
  homepageUrl?: string;
  active: boolean;
  /** SkillCenter 官方标记（additive；其余来源缺省为 falsy 不展示） */
  isOfficial?: boolean;
  /** SkillCenter 推荐标记（additive；其余来源缺省为 falsy 不展示） */
  isRecommended?: boolean;
  /** 标签 chips（SkillCenter tagList；其余来源缺省为空数组不展示） */
  tags?: string[];
}

export interface BotEditorMcp {
  serverCode: string;
  name: string;
  description?: string;
  active: boolean;
  source?: 'market' | 'workshop';
}

export interface BotEditorCli {
  code: string;
  name: string;
  command?: string;
  description?: string;
}

export type BotCliDeliveryStatus = 'pending' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface BotEditorCliState extends BotEditorCli {
  identity: 'owner' | 'caller';
  isDefault: boolean;
  desired?: boolean;
  installed?: boolean;
  legacyRuntime: boolean;
  status?: BotCliDeliveryStatus;
  lastError?: string;
  lastOperationId?: string;
}

export interface BotCapabilitySet {
  id: string;
  name: string;
  description?: string;
  isDefault: boolean;
  active: boolean;
  skills: BotEditorSkill[];
  mcps: BotEditorMcp[];
  clis: BotEditorCli[];
}

export interface BotRenderScreen {
  id: number;
  name: string;
  cdnUrl: string;
  creatorId: string;
  createdAt?: string;
  updatedAt?: string;
}

export interface BotRenderScreenInput {
  name: string;
  cdnUrl: string;
}

export type ServicePublicationStatus = 'draft' | 'deploying' | 'prestable' | 'staging' | 'running' | 'offline';
export type ServicePublicationAction =
  | 'publish_staging'
  | 'publish_online'
  | 'restart_publish'
  | 'cancel_staging'
  | 'upgrade'
  | 'offline'
  | 'retry'
  | 'delete'
  | 'reset_to_draft';

export type PublishFailureStep = 'build' | 'deploy' | 'start' | 'unknown';
export type PublishFailureStage = 'verify' | 'online' | 'unknown';
export type PublishFailureAction = 'publish_staging' | 'publish_online' | 'restart_publish';

export interface PublishDeviceFailure {
  instanceId: string;
  code: string;
  message: string;
  execution: 'executed' | 'not_executed' | 'unknown';
  exitCode?: number | null;
}

/** 发布失败摘要（后端 project_failure 投影后的安全结构）。 */
export interface PublishFailure {
  code: string;
  message: string;
  step: PublishFailureStep;
  action: PublishFailureAction;
  stage: PublishFailureStage;
  occurredAt: string;
  workflowId?: string | null;
  operationId?: string | null;
  failedCount: number;
  devices: PublishDeviceFailure[];
}

export interface ServicePublication {
  publicationId: number;
  cardId: string;
  version: number;
  status: ServicePublicationStatus;
  internalStatus: string;
  liveVersion?: number;
  availableActions: ServicePublicationAction[];
  deployment?: {
    action: string;
    target: string;
    status: 'running' | 'failed';
    errorMessage?: string;
    /** 后端当前性校验后的结构化失败摘要；null/缺失表示无可展示的当前失败。 */
    failure?: PublishFailure;
    /** 部署开始时间（失败详情展示用；后端可为空） */
    startedAt?: string;
    /** 部署失败完成时间（失败详情展示用；后端可为空） */
    finishedAt?: string;
  };
  approval?: { required: boolean; status?: string; approvalId?: string; approvalUrl?: string };
  /** 原始发布单 ext（仅前端防御性当前性复核；不直接展示）。 */
  ext?: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
}

// --- BaaS batched publish progress (read-only detail view) ---
export type BaasPublishStatus =
  | 'PENDING'
  | 'ACTIVE'
  | 'APPROVING'
  | 'REJECTED'
  | 'FAILED'
  | 'SUCCESS'
  | 'REVOKED';
export type BaasBatchStatus = 'PENDING' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'ROLLED_BACK';
export type BaasPublishStage =
  | 'PREPUB'
  | 'GRAY'
  | 'PROD_FIRST_BATCH'
  | 'PROD_OTHER_BATCH'
  | 'SUCCESS';

export interface PublishProgressDevice {
  device_id?: string | number;
  device_uuid?: string;
  event_type?: string;
  result_status: string;
  result_message?: string;
  publish_retry_count?: number;
  publish_manual_retry_count?: number;
  gmt_create?: string;
}

export interface PublishProgressBatch {
  batch_id: string | number;
  batch_index: number;
  stage: string;
  status: BaasBatchStatus | string;
  devices: PublishProgressDevice[];
}

export interface PublishProgressStage {
  stage: BaasPublishStage | string;
  status: string;
  batches_completed: number;
  batches_total: number;
  devices_processed: number;
  devices_failed: number;
  devices_total: number;
}

export interface PublishProgress {
  publish_id: number;
  status: BaasPublishStatus | string;
  current_stage?: BaasPublishStage | string;
  overall_progress: {
    total_batches: number;
    completed_batches: number;
    total_devices: number;
    processed_devices: number;
    failed_devices: number;
    progress_percentage: number;
  };
  stages: PublishProgressStage[];
  device_details?: PublishProgressBatch[];
  failed_devices?: PublishProgressDevice[];
  skipped_devices?: PublishProgressDevice[];
  timeline?: { gmt_create?: string; gmt_modified?: string; estimated_remaining_seconds?: number | null };
  replica_shortfall?: number;
}

export interface BotEditorResource {
  path: string;
  /** 请求该条目时使用的目录；空字符串表示根目录响应。 */
  parentPath: string;
  name: string;
  type: 'file' | 'folder';
  size?: number;
}

export type BotEditorResourcePreview =
  | { kind: 'text'; content: string; contentType: string }
  | { kind: 'image'; blob: Blob; contentType: string };

export interface BotEditorRoutine {
  id: string;
  name: string;
  cron: string;
  command: string;
  enabled: boolean;
  timezone?: string;
  model?: string;
  timeoutSecs?: number;
  modifiedAt?: string;
  /** 后端若提供则展示；不可用时 UI 明确展示占位，不在前端推算。 */
  nextRunAt?: string;
}

export interface BotEditorRoutineInput {
  name: string;
  cron: string;
  command: string;
  enabled: boolean;
  timezone?: string;
  model?: string;
  timeoutSecs: number;
}
export interface BotEditorModel {
  runtime?: string;
  engine?: string[];
  id: string;
  name: string;
  provider: string;
}
export interface BotEditorRoutineRun {
  id: string;
  status: string;
  startedAt?: string;
  finishedAt?: string;
}

export interface BotEditorEngineStatus {
  engine: string;
  activeConnections: number;
  running: boolean;
}
