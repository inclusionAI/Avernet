import type { ManagementEventOptions } from './managementTypes';

export interface ManagementPermissionWrite {
  botOwnerId: string;
  botId: string | null;
  canView: boolean;
  canExecute: boolean;
  canEdit: boolean;
}

export interface ManagementPolicyWrite {
  enabled: boolean;
  autoDraft: boolean;
  dailyTime: string;
  dailyConfigured: boolean;
  expectedVersion: number;
  executionEnvironment?: 'pre' | 'prod';
  minimumImpact?: 'medium' | 'high';
  notificationRecipients?: string[];
  expectedNotificationVersion?: number;
}

export interface ManagementNotificationWrite {
  robotCode: string;
  appSecret?: string;
  onFailureUsers: { userId: string; name?: string }[];
  onFailureGroups: { openConversationId: string; name?: string }[];
  onFailureMessageTitle: string | null;
  onFailureMessageIncludeRunLink: boolean;
  notifyOn?: string[];
  eventOptions?: Record<string, ManagementEventOptions>;
}

export interface ManagementCallbackWrite {
  name: string;
  url: string;
  secret?: string;
  notifyOn: string[];
  enabled: boolean;
  timeoutMs: number;
  maxRetries: number;
  retryDelayMs: number;
  includeNodeOutput: boolean;
}
