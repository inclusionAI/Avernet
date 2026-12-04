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
  description?: string;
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
    /** 部署开始时间（失败详情展示用；后端可为空） */
    startedAt?: string;
    /** 部署失败完成时间（失败详情展示用；后端可为空） */
    finishedAt?: string;
  };
  approval?: { required: boolean; status?: string; approvalId?: string; approvalUrl?: string };
  createdAt: string;
  updatedAt: string;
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
  runtime?: string;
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
  runtime?: string;
  timeoutSecs: number;
}
export interface BotModelTarget { stage?: 'draft' | 'verify' | 'online'; device_uuid?: string }
export interface BotEditorModel {
  upstream_provider_id?: string;
  upstream_provider_name?: string;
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
