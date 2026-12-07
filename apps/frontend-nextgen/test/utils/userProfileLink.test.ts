import { userProfileUrl } from '@/utils/userProfileLink';

jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    getUserProfileUrl: (userId: string) => ({
      status: 'available',
      value: userId === '35983' ? 'https://example.test/profile/35983' : null,
    }),
  }),
}));

describe('userProfileUrl', () => {
  it('builds the employee profile URL from a work number', () => {
    expect(userProfileUrl('35983')).toBe('https://example.test/profile/35983');
    expect(userProfileUrl(' 35983 ')).toBe('https://example.test/profile/35983');
  });

  it('returns undefined for blank work numbers', () => {
    expect(userProfileUrl('')).toBeUndefined();
    expect(userProfileUrl('   ')).toBeUndefined();
    expect(userProfileUrl(undefined)).toBeUndefined();
  });

  it('returns undefined when the deployment provides no profile page', () => {
    expect(userProfileUrl('unknown-user')).toBeUndefined();
  });
});
