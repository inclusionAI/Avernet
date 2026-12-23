/** @jest-environment jsdom */
import { render, screen } from '@testing-library/react';
import BotInfoCell from '@/components/BotWorkshop/BotCard/BotInfoCell';
import { mapBotDto } from '@/services/botWorkshop/botMapper';

// 仓库未接入全局 jest-dom，断言使用原生匹配器。
const botOf = (callType?: string) =>
  mapBotDto({
    bot_id: 'bot-1',
    bot_name: '团队空间 Bot',
    engine: 'openclaw',
    status: 'ACTIVE',
    ...(callType ? { call_type: callType } : {}),
  }).item;

it('目录下发 call_type=caller 时卡片领域对象透传该值，并在名称旁显示 Caller 标识', () => {
  const bot = botOf('caller');
  expect(bot.callType).toBe('caller');
  render(<BotInfoCell bot={bot} />);
  expect(screen.getByText('Caller')).toBeTruthy();
});

it('未下发 call_type 的 Bot 卡片不显示 Caller 标识', () => {
  render(<BotInfoCell bot={botOf()} />);
  expect(screen.queryByText('Caller')).toBeNull();
});
