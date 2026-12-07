/** @jest-environment jsdom */
import { BotTeamPersonName } from '@/pages/Lab/Todos/components/bot-team/BotTeamPersonName';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    getUserProfileUrl: (userId: string) => ({
      status: 'available',
      value: `https://example.test/profile/${userId}`,
    }),
  }),
}));

describe('BotTeamPersonName（小队创建人/更新人展示）', () => {
  it('优先展示花名，并链接到员工信息页', () => {
    render(<BotTeamPersonName workNo="35983" nickname="蒋建" />);

    const link = screen.getByRole('link', { name: '蒋建' });
    expect(link).toBeInTheDocument();
    expect(link).toHaveAttribute('href', 'https://example.test/profile/35983');
    expect(link).toHaveAttribute('target', '_blank');
  });

  it('无花名时降级展示工号但保留员工信息页链接', () => {
    render(<BotTeamPersonName workNo="35983" />);

    expect(screen.getByRole('link', { name: '35983' })).toHaveAttribute(
      'href',
      'https://example.test/profile/35983',
    );
  });

  it('工号也为空时展示占位符且不渲染链接', () => {
    render(<BotTeamPersonName />);

    expect(screen.getByText('—')).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });
});
