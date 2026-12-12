/** @jest-environment jsdom */

import { BotManagementRuntimeItems } from '@/components/BotWorkshop/BotCard/BotManagementRuntimeItems';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

const createBot = (
  engine: string,
  botType: 'service' | 'personal',
  canOpenEvalHistory = false,
  canOpenServiceBotEvaluation = false,
) => {
  const bot = mapBotDto({
    bot_id: 'evaluation-bot',
    bot_name: 'Evaluation Bot',
    active_engine: engine,
    bot_type: botType,
    display_state: 'running',
    template_type: engine === 'claude_code' ? 'myTemplate' : undefined,
    actions: ['view', 'chat'],
  }).item;
  bot.canOpenEvalHistory = canOpenEvalHistory;
  bot.canOpenServiceBotEvaluation = canOpenServiceBotEvaluation;
  return bot;
};

const renderMenu = (bot: ReturnType<typeof createBot>) => {
  const onClose = jest.fn();
  const onOpenEvalHistory = jest.fn();
  render(
    <BotManagementRuntimeItems
      bot={bot}
      lockedByOther={false}
      onClose={onClose}
      onConfirm={jest.fn()}
      onOpenEvalHistory={onOpenEvalHistory}
    />,
  );
  return { onClose, onOpenEvalHistory };
};

describe('Bot management evaluation history', () => {
  test('service draft bot with edit permission can start evaluation', () => {
    const bot = createBot('openclaw', 'service', true, true);
    bot.lifecycle = 'draft';
    const onClose = jest.fn();
    const onOpenEvaluation = jest.fn();
    render(
      <BotManagementRuntimeItems
        bot={bot}
        lockedByOther={false}
        onClose={onClose}
        onConfirm={jest.fn()}
        onOpenEvaluation={onOpenEvaluation}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '发起评测' }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onOpenEvaluation).toHaveBeenCalledWith(bot);
  });

  test('service draft bot without edit permission hides start evaluation', () => {
    const bot = createBot('openclaw', 'service', false, false);
    bot.lifecycle = 'draft';
    const onOpenEvaluation = jest.fn();
    render(
      <BotManagementRuntimeItems
        bot={bot}
        lockedByOther={false}
        onClose={jest.fn()}
        onConfirm={jest.fn()}
        onOpenEvaluation={onOpenEvaluation}
      />,
    );

    expect(screen.queryByRole('button', { name: '发起评测' })).not.toBeInTheDocument();
    expect(onOpenEvaluation).not.toHaveBeenCalled();
  });

  test('openclaw service bot with edit permission shows history entry', () => {
    const bot = createBot('openclaw', 'service', true);
    const { onClose, onOpenEvalHistory } = renderMenu(bot);

    const entry = screen.getByRole('button', { name: '历史评测记录' });
    fireEvent.click(entry);

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onOpenEvalHistory).toHaveBeenCalledWith(bot);
  });

  test('service bot without edit permission hides evaluation history', () => {
    const { onOpenEvalHistory } = renderMenu(
      createBot('openclaw', 'service', false, false),
    );

    expect(screen.queryByRole('button', { name: '历史评测记录' })).not.toBeInTheDocument();
    expect(onOpenEvalHistory).not.toHaveBeenCalled();
  });

  test.each([
    ['aicoding', 'service'],
    ['applicationcoding', 'service'],
    ['claude_code', 'service'],
    ['claude_code', 'personal'],
    ['openclaw', 'personal'],
  ] as const)('%s %s bot hides evaluation history', (engine, botType) => {
    const { onOpenEvalHistory } = renderMenu(createBot(engine, botType, false, false));

    expect(screen.queryByRole('button', { name: '历史评测记录' })).not.toBeInTheDocument();
    expect(onOpenEvalHistory).not.toHaveBeenCalled();
  });
});
