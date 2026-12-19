/** @jest-environment jsdom */

import type { ComponentProps } from 'react';
import { DetailPanelContent } from '@/pages/BotWorkshop/Detail/DetailPanelContent';
import { desktopCapabilityPolicy } from '@/services/botWorkshop/desktopCapabilityPolicy';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

jest.mock('@/components/BotWorkshop/Editor/CapabilityPanel', () => ({
  CapabilityPanel: ({ cliOptions, authenticatedUserId }: { cliOptions?: { serviceBot: boolean }; authenticatedUserId?: string }) =>
    cliOptions?.serviceBot ? <div>CLI {authenticatedUserId}</div> : null,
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

test('工坊直接展示服务 Bot CLI，切换用户时使用新身份', () => {
  const { rerender } = render(<DetailPanelContent {...props} />);
  expect(screen.getByText('CLI user-1')).toBeInTheDocument();
  rerender(<DetailPanelContent {...props} authenticatedUserId="user-2" />);
  expect(screen.getByText('CLI user-2')).toBeInTheDocument();
  expect(screen.queryByText('CLI user-1')).not.toBeInTheDocument();
});
