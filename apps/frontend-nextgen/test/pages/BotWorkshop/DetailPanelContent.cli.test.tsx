/** @jest-environment jsdom */

import type { ComponentProps } from 'react';
import { DetailPanelContent } from '@/pages/BotWorkshop/Detail/DetailPanelContent';
import { botWorkshopCliController } from '@/services/backendApi/bots/botWorkshopCliController';
import { desktopCapabilityPolicy } from '@/services/botWorkshop/desktopCapabilityPolicy';
import '@testing-library/jest-dom';
import { act, render, screen } from '@testing-library/react';

jest.mock('@/services/backendApi/bots/botWorkshopCliController', () => ({
  botWorkshopCliController: { getAvailability: jest.fn() },
}));
jest.mock('@/components/BotWorkshop/Editor/CapabilityPanel', () => ({
  CapabilityPanel: ({ cliVisible }: { cliVisible: boolean }) => <div>{cliVisible ? 'CLI available' : 'CLI hidden'}</div>,
}));

type DetailProps = ComponentProps<typeof DetailPanelContent>;
const editor: Pick<DetailProps['editor'], 'skills' | 'skillSets'> = { skills: [], skillSets: [] };

const props: DetailProps = {
  authenticatedUserId: 'user-1',
  bot: { id: 'bot-1', ownerId: 'owner-1', deployment: 'cloud', serviceMode: 'service' } as DetailProps['bot'],
  editor: editor as DetailProps['editor'],
  advanced: {} as DetailProps['advanced'],
  desktopPolicy: desktopCapabilityPolicy('cloud', 'openclaw'),
  more: undefined,
  tab: 'capability',
  hostingAllowed: false,
  editable: true,
  isOwner: false,
  compact: false,
  currentSpaceId: undefined,
  runtimeStage: undefined,
  onOpenFolder: jest.fn(),
};

test('工坊只在探测放行后显示 CLI，切换用户时重新探测', async () => {
  const availability = jest.mocked(botWorkshopCliController.getAvailability);
  availability.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
  const { rerender } = render(<DetailPanelContent {...props} />);
  expect(screen.getByText('CLI hidden')).toBeInTheDocument();
  expect(await screen.findByText('CLI available')).toBeInTheDocument();

  await act(async () => {
    rerender(<DetailPanelContent {...props} authenticatedUserId="user-2" />);
  });
  expect(screen.getByText('CLI hidden')).toBeInTheDocument();
  expect(availability.mock.calls).toEqual([['user-1'], ['user-2']]);
});
