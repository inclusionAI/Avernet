/** @jest-environment jsdom */
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import BotTagsCell from '@/components/BotWorkshop/BotCard/BotTagsCell';
import { mapBotDto } from '@/services/botWorkshop/botMapper';

const botOf = (callType: string) =>
  mapBotDto({
    bot_id: 'b1',
    bot_name: 'Bot',
    active_engine: 'openclaw',
    bot_type: 'service',
    call_type: callType,
  }).item;

it('管理列表为 caller Bot 展示 Caller chip', () => {
  render(<BotTagsCell bot={botOf('caller')} />);
  expect(screen.getByText('Caller')).toBeInTheDocument();
});

it('owner Bot 不展示 Caller chip', () => {
  render(<BotTagsCell bot={botOf('owner')} />);
  expect(screen.queryByText('Caller')).not.toBeInTheDocument();
});
