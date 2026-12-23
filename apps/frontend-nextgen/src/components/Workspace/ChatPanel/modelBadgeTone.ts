import type { BadgeTone } from '@/components/ui';

/** 能力/阶段标签配色：多模态=能力（紫）、对话=场景（绿）、试运行=阶段（琥珀）、推荐=运营（主色）。 */
export const MODEL_BADGE_TONE: Record<string, BadgeTone> = {
  多模态: 'purple',
  对话: 'success',
  试运行: 'warning',
  推荐: 'primary',
};

export function modelBadgeTone(label: string): BadgeTone {
  return MODEL_BADGE_TONE[label] ?? 'primary';
}
