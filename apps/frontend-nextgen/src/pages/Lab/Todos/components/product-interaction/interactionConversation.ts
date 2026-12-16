import type {
  TodoProductInteraction,
  TodoProductInteractionDeliveryState,
  TodoProductInteractionResponseType,
} from '@/domain/todos/models';

export const TODO_ASSISTANT_NAME = '待办助手';

export const INTERACTION_STATE_LABELS: Record<TodoProductInteractionDeliveryState, string> = {
  sending: '发送中',
  delivery_unknown: '结果确认中',
  succeeded: '已返回',
  failed: '发送失败',
  cancel_requested: '停止请求已提交',
  cancelled: '已确认停止',
};

export const INTERACTION_STATE_CLASSES: Record<TodoProductInteractionDeliveryState, string> = {
  sending: 'border-info/30 bg-info/5 text-info',
  delivery_unknown: 'border-warning/40 bg-warning/10 text-warning',
  succeeded: 'border-success/30 bg-success/10 text-success',
  failed: 'border-destructive/30 bg-destructive/5 text-destructive',
  cancel_requested: 'border-warning/40 bg-warning/10 text-warning',
  cancelled: 'border-border bg-muted/50 text-muted-foreground',
};

export const INTERACTION_RESPONSE_LABELS: Record<TodoProductInteractionResponseType, string> = {
  DO_NOTHING: '无需调整',
  OPTIMIZE: '调整方案',
  RE_DO: '重新执行',
  SHUTDOWN: '停止任务',
};

export const INTERACTION_RESPONSE_CLASSES: Record<TodoProductInteractionResponseType, string> = {
  DO_NOTHING: 'border-destructive/30 bg-destructive/10 text-destructive',
  OPTIMIZE: 'border-border bg-muted/50 text-muted-foreground',
  RE_DO: 'border-border bg-muted/50 text-muted-foreground',
  SHUTDOWN: 'border-warning/40 bg-warning/10 text-warning',
};

export interface InteractionConversation {
  conversationId: string;
  interactions: TodoProductInteraction[];
}

export function formatInteractionTime(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false });
}

export function buildInteractionConversations(interactions: TodoProductInteraction[]): InteractionConversation[] {
  return interactions.map((interaction) => ({
    conversationId: interaction.interactionId,
    interactions: [interaction],
  }));
}

export function interactionMessageCount(conversation: InteractionConversation): number {
  return conversation.interactions.reduce((count, interaction) => count + 1 + (interaction.response ? 1 : 0), 0);
}
