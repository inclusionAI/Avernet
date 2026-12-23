import type { BotModelBadge } from '@/capabilities';

/** 多模态视觉输入能力标签文案；模型徽标配置以该文案声明多模态能力。 */
export const MULTIMODAL_BADGE_LABEL = '多模态';

/** 能力/阶段标签文案（与内源 modelBadgeConfig 约定一致）。 */
export const MODEL_BADGE_LABELS = {
  multimodal: MULTIMODAL_BADGE_LABEL,
  conversation: '对话',
  trial: '试运行',
  recommended: '推荐',
} as const;

/** 读取模型徽标标签列表：多标签 labels 优先，回退单标签 label（兼容既有配置）。 */
export function getModelBadgeLabels(badge?: BotModelBadge | null): string[] {
  if (!badge) return [];
  if (badge.labels && badge.labels.length > 0) return badge.labels;
  return badge.label ? [badge.label] : [];
}

/** 模型是否声明支持多模态视觉输入（以「多模态」徽标为唯一前端数据源）。 */
export function isMultimodalBadge(badge?: BotModelBadge | null): boolean {
  return getModelBadgeLabels(badge).includes(MULTIMODAL_BADGE_LABEL);
}
