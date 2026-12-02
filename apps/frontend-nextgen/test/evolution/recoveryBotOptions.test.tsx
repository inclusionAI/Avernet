/** @jest-environment jsdom */
// Load Jest before the Umi-dependent module graph.
import { beforeEach, expect, it, jest } from '@jest/globals';

import type { RecoveryBotOption } from '@/domain/recovery/types';
import { RecoveryBotFilter, RecoverySettings } from '@/pages/EvolutionFactory/Recovery/RecoveryBotOptions';
import { recoveryService } from '@/services/recovery/recoveryService';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, within } from '@testing-library/react';

jest.mock('@umijs/max', () => ({ history: { push: jest.fn(), replace: jest.fn() } }));

jest.mock('@/services/recovery/recoveryService', () => ({
  recoveryService: { bots: jest.fn(), configure: jest.fn() },
}));
const bots: RecoveryBotOption[] = [
  {
    botRef: 'own',
    botName: 'Owned Bot',
    botId: 'own-bot-full-id',
    ownerId: 'owner',
    ownerVerified: true,
    env: 'prod',
    botType: 'personal',
    activeEngine: 'openclaw',
    canConfigure: true,
  },
  {
    botRef: 'collaborating',
    botName: 'Collaborating Bot',
    ownerVerified: true,
    botId: 'collaborating-id',
    ownerId: 'other',
    env: 'prod',
    botType: 'personal',
    isCollaborator: true,
    canConfigure: false,
    configurationDisabledReason: '当前空间不可修改此 Bot 配置',
  },
  {
    botRef: 'service',
    botName: 'Service Bot',
    botId: 'service-id',
    ownerId: 'other',
    env: 'prod',
    botType: 'service',
    canConfigure: false,
    configurationDisabledReason: '服务 Bot 请联系平台评估开启',
  },
  {
    botRef: 'pre',
    botName: 'Pre Bot',
    botId: 'pre-id',
    ownerId: 'legacy-entity',
    ownerVerified: false,
    env: 'pre',
    botType: 'personal',
    canConfigure: false,
    configurationDisabledReason: '仅支持生产环境 Bot 的诊断自愈配置',
  },
];
beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(recoveryService.bots).mockResolvedValue({ items: bots, nextCursor: null });
  jest.mocked(recoveryService.configure).mockResolvedValue({ updated: 1, failed: [] });
});

it('shows colored type and verified collaboration badges and Owner IDs in settings without granting writes', async () => {
  render(<RecoverySettings spaceId="42" onClose={() => {}} onChanged={() => {}} />);
  const own = (await screen.findByText('Owned Bot')).closest('li')!;
  const collaborative = screen.getByText('Collaborating Bot').closest('li')!;
  const service = screen.getByText('Service Bot').closest('li')!;
  const pre = screen.getByText('Pre Bot').closest('li')!;
  expect(within(own).getByText('非服务化 Bot')).toHaveClass('text-primary');
  expect(within(service).getByText('服务 Bot')).toHaveClass('text-warning');
  expect(within(collaborative).getByText('协作')).toHaveClass('text-purple');
  expect(within(service).queryByText('协作')).not.toBeInTheDocument();
  expect(within(service).getByText('Owner 工号：—')).toBeInTheDocument();
  expect(within(own).getByText('Bot ID：own-bot-full-id')).toBeInTheDocument();
  expect(within(own).getByText('Owner 工号：owner')).toBeInTheDocument();
  expect(within(pre).getByText('Owner 工号：—')).toBeInTheDocument();
  expect(screen.queryByText('个人 Bot')).not.toBeInTheDocument();
  expect(within(collaborative).getByRole('switch')).toBeDisabled();
  expect(within(service).getByRole('switch')).toBeDisabled();
  expect(within(pre).getByRole('switch')).toBeDisabled();
  fireEvent.focus(within(collaborative).getByLabelText('协作：通过 Bot 协作授权可查看'));
  expect(await screen.findByRole('tooltip')).toHaveTextContent('通过 Bot 协作授权可查看');
  fireEvent.click(within(own).getByRole('switch'));
  expect(recoveryService.configure).toHaveBeenCalledWith('42', { botRef: 'own', version: 0, enabled: true });
});

it('uses the same identity and badges in the Bot filter and preserves selection', async () => {
  const onSelect = jest.fn();
  render(<RecoveryBotFilter spaceId="42" onSelect={onSelect} />);
  fireEvent.click(screen.getByRole('button', { name: '全部 Bot' }));
  const own = (await screen.findByText('Owned Bot')).closest('button')!;
  const collaborative = screen.getByText('Collaborating Bot').closest('button')!;
  const service = screen.getByText('Service Bot').closest('button')!;
  expect(within(own).getByText('非服务化 Bot')).toHaveClass('text-primary');
  expect(within(service).getByText('服务 Bot')).toHaveClass('text-warning');
  expect(within(collaborative).getByText('协作')).toHaveClass('text-purple');
  expect(within(service).queryByText('协作')).not.toBeInTheDocument();
  expect(within(collaborative).getByText('Owner 工号：other')).toBeInTheDocument();
  expect(within(collaborative).getByText('Bot ID：collaborating-id')).toBeInTheDocument();
  expect(collaborative).toHaveAccessibleName(/通过 Bot 协作授权可查看/);
  fireEvent.click(collaborative);
  expect(onSelect).toHaveBeenCalledWith(bots[1]);
});
