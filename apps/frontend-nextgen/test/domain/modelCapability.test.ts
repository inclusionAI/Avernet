import { getModelBadgeLabels, isMultimodalBadge, MULTIMODAL_BADGE_LABEL } from '@/domain/modelCapability';
import { expect, it } from '@jest/globals';

it('单标签徽标回退为单元素列表', () => {
  expect(getModelBadgeLabels({ label: '推荐' })).toEqual(['推荐']);
});

it('labels 非空时优先于 label', () => {
  expect(getModelBadgeLabels({ label: '推荐', labels: ['多模态', '试运行'] })).toEqual(['多模态', '试运行']);
});

it('无徽标或空徽标返回空列表', () => {
  expect(getModelBadgeLabels(null)).toEqual([]);
  expect(getModelBadgeLabels({})).toEqual([]);
});

it('仅「多模态」标签判定为多模态模型', () => {
  expect(isMultimodalBadge({ labels: [MULTIMODAL_BADGE_LABEL] })).toBe(true);
  expect(isMultimodalBadge({ labels: ['对话', '试运行'] })).toBe(false);
  expect(isMultimodalBadge(null)).toBe(false);
});
