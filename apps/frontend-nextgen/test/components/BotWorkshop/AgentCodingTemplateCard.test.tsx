/** @jest-environment jsdom */
import { AgentCodingTemplateCard } from '@/components/BotWorkshop/CreateBotModal/agentCoding/AgentCodingTemplateCard';
import { getTemplateReleaseStage, type AgentCodingTemplate } from '@/services/botWorkshop/agentCodingTemplateService';
import { fireEvent, render, screen } from '@testing-library/react';

const makeTemplate = (overrides: Partial<AgentCodingTemplate> = {}): AgentCodingTemplate => ({
  key: 'template-key',
  versionId: 'version-1',
  name: '模板 Bot',
  description: '模板描述',
  engine: 'aicoding',
  templateType: 'generalCoding',
  source: 'official',
  fields: [],
  config: {},
  raw: {},
  capabilityTags: [],
  ...overrides,
});

test('AgentCoding 官方推荐不展示负责人，描述保留原有正文颜色', () => {
  render(
    <AgentCodingTemplateCard
      template={makeTemplate({ ownerName: '模板负责人' })}
      selected={false}
      onSelect={jest.fn()}
    />,
  );

  expect(screen.queryByText('模板负责人')).toBeNull();
  expect(screen.getByText('模板描述').className).toContain('text-foreground/70');
});

test('模板市场展示负责人，白名单状态在卡片右下角展示绶带', () => {
  render(
    <AgentCodingTemplateCard
      template={makeTemplate({
        source: 'market',
        ownerName: '模板负责人',
        templateReleaseStage: 'whitelist',
      })}
      selected={false}
      onSelect={jest.fn()}
    />,
  );

  expect(screen.getByText('负责人：模板负责人')).toBeTruthy();
  expect(screen.getByLabelText('白名单阶段').textContent).toContain('白名单');
});

test('在线模板不展示白名单绶带', () => {
  render(
    <AgentCodingTemplateCard
      template={makeTemplate({ templateReleaseStage: 'online' })}
      selected={false}
      onSelect={jest.fn()}
    />,
  );

  expect(screen.queryByLabelText('白名单阶段')).toBeNull();
});

test('白名单判断沿用旧版状态字段和优先级', () => {
  expect(getTemplateReleaseStage({ bot_template_config: { status: 'pre_published' } })).toBe('whitelist');
  expect(getTemplateReleaseStage({ bot_template_config: { status: 'whitelist' } })).toBe('whitelist');
  expect(getTemplateReleaseStage({ template_config: { bot_template_config: { status: 'online' } } })).toBe('online');
  expect(getTemplateReleaseStage({ bot_template_config: { status: 'published' } })).toBe('online');
  expect(
    getTemplateReleaseStage({
      bot_template_config: { status: 'pre_published' },
      template_config: { bot_template_config: { status: 'online' } },
    }),
  ).toBe('whitelist');
  expect(getTemplateReleaseStage({ status: 'whitelist' })).toBeUndefined();
});


test('AgentCoding 模板卡保持紧凑字号、常显手册和原有选中交互', () => {
  const onSelect = jest.fn();
  const template = makeTemplate({ capabilityTags: ['代码理解'], manualUrl: 'https://example.com/manual' });
  const { rerender } = render(<AgentCodingTemplateCard template={template} selected={false} onSelect={onSelect} />);
  const card = screen.getByRole('button');
  expect(card.className).toContain('min-h-[88px]');
  expect(screen.getByText('模板 Bot').className).toContain('text-xs');
  expect(screen.getByText('模板 Bot').className).toContain('leading-4');
  expect(screen.getByText('模板描述').className).toContain('text-[10px]');
  expect(screen.getByText('模板描述').className).toContain('leading-[14px]');
  expect(screen.getByText('代码理解').className).toContain('text-[9px]');
  expect(screen.getByRole('link', { name: '模板 Bot 使用手册' }).className).not.toContain('opacity-0');
  fireEvent.click(screen.getByRole('link'));
  expect(onSelect).not.toHaveBeenCalled();
  fireEvent.click(card);
  fireEvent.keyDown(card, { key: 'Enter' });
  fireEvent.keyDown(card, { key: ' ' });
  expect(onSelect).toHaveBeenCalledTimes(3);
  rerender(<AgentCodingTemplateCard template={template} selected onSelect={onSelect} />);
  expect(card.getAttribute('aria-pressed')).toBe('true');
  expect(card.className).toContain('border-primary/40');
  expect(card.querySelector('.lucide-check')).toBeNull();
  rerender(<AgentCodingTemplateCard template={template} selected disabled onSelect={onSelect} />);
  fireEvent.click(card);
  fireEvent.keyDown(card, { key: 'Enter' });
  expect(onSelect).toHaveBeenCalledTimes(3);
  expect(card.tabIndex).toBe(-1);
});
