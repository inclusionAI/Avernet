/** @jest-environment jsdom */
import { useServiceBotEvalMenuVisibility } from '@/hooks/useServiceBotEvalMenuVisibility';
import { mapBotDto } from '@/services/bots/botMapper';
import { serviceBotEvalService } from '@/services/botWorkshop/serviceBotEvalService';
import { renderHook, waitFor } from '@testing-library/react';

const createServiceBot = (
  botId: string,
  lifecycle: 'draft' | 'running',
  actions: string[] = [],
  ownerId = 'owner-id',
) => {
  const bot = mapBotDto({
    bot_id: botId,
    card_id: `${botId}:1`,
    bot_name: `Service bot ${botId}`,
    bot_type: 'service',
    kind: 'service',
    engine: 'openclaw',
    display_state: lifecycle === 'draft' ? 'DRAFT' : 'ACTIVE',
    owner_entity_id: ownerId,
    actions,
  }).item;
  bot.lifecycle = lifecycle;
  return bot;
};

const createPersonalBot = () =>
  mapBotDto({
    bot_id: 'personal-bot',
    bot_name: 'Personal bot',
    bot_type: 'personal',
    kind: 'personal',
    engine: 'openclaw',
    display_state: 'ACTIVE',
    owner_entity_id: 'owner-id',
  }).item;

it('derives evaluation menu availability locally without per-bot detail requests', () => {
  const draftBot = createServiceBot('draft-bot', 'draft');
  const runningBot = createServiceBot('running-bot', 'running');
  const personalBot = createPersonalBot();

  const { result } = renderHook(() =>
    useServiceBotEvalMenuVisibility([draftBot, runningBot, personalBot], 'owner-id'),
  );

  expect(result.current.map((bot) => bot.canOpenServiceBotEvaluation)).toEqual([
    true,
    false,
    false,
  ]);
  expect(result.current.map((bot) => bot.canOpenEvalHistory)).toEqual([true, true, false]);
});

it('uses the explicit edit permission, not view-only visibility', () => {
  const readOnlyBot = createServiceBot(
    'read-only-bot',
    'running',
    ['view', 'view_config'],
    'other-user',
  );
  const editBot = createServiceBot('edit-bot', 'draft', ['view', 'edit'], 'other-user');
  const ownedBot = createServiceBot('owned-bot', 'draft', [], 'owner-id');

  const { result } = renderHook(() =>
    useServiceBotEvalMenuVisibility(
      [readOnlyBot, editBot, ownedBot],
      'owner-id',
    ),
  );

  expect(result.current.map((bot) => bot.canOpenEvalHistory)).toEqual([
    false,
    true,
    true,
  ]);
  expect(result.current.map((bot) => bot.canOpenServiceBotEvaluation)).toEqual([
    false,
    true,
    true,
  ]);
});
