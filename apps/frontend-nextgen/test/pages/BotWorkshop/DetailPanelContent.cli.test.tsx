/** @jest-environment jsdom */

import type { ComponentProps } from 'react';
import { DetailPanelContent } from '@/pages/BotWorkshop/Detail/DetailPanelContent';
import { desktopCapabilityPolicy } from '@/services/botWorkshop/desktopCapabilityPolicy';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

jest.mock('@/components/BotWorkshop/Editor/CapabilityPanel', () => ({
  CapabilityPanel: ({
    cliOptions,
    desktop,
    authenticatedUserId,
  }: {
    cliOptions?: { serviceBot: boolean };
    desktop?: boolean;
    authenticatedUserId?: string;
  }) => (
    <div
      data-testid="capability-panel"
      data-desktop={String(Boolean(desktop))}
      data-cli-options={cliOptions ? JSON.stringify(cliOptions) : 'none'}
    >
      {cliOptions?.serviceBot ? `CLI ${authenticatedUserId}` : null}
    </div>
  ),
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
  expect(screen.getByTestId('capability-panel')).toHaveAttribute('data-cli-options', JSON.stringify({ serviceBot: true }));
  rerender(<DetailPanelContent {...props} authenticatedUserId="user-2" />);
  expect(screen.getByText('CLI user-2')).toBeInTheDocument();
  expect(screen.queryByText('CLI user-1')).not.toBeInTheDocument();
});

test('桌面端 Bot 不传入 cliOptions 且标记 desktop，云端个人 Bot 仍传入 serviceBot=false', () => {
  const { rerender } = render(
    <DetailPanelContent
      {...props}
      bot={{ id: 'desktop_bot_1', ownerId: 'owner-1', deployment: 'local', serviceMode: 'non-service' } as DetailProps['bot']}
      desktopPolicy={desktopCapabilityPolicy('local', 'openclaw')}
    />,
  );
  expect(screen.getByTestId('capability-panel')).toHaveAttribute('data-desktop', 'true');
  expect(screen.getByTestId('capability-panel')).toHaveAttribute('data-cli-options', 'none');

  rerender(
    <DetailPanelContent
      {...props}
      bot={{ id: 'cloud_personal_1', ownerId: 'owner-1', deployment: 'cloud', serviceMode: 'non-service' } as DetailProps['bot']}
      desktopPolicy={desktopCapabilityPolicy('cloud', 'openclaw')}
    />,
  );
  expect(screen.getByTestId('capability-panel')).toHaveAttribute('data-desktop', 'false');
  expect(screen.getByTestId('capability-panel')).toHaveAttribute('data-cli-options', JSON.stringify({ serviceBot: false }));
});
