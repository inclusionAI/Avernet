import { isDefaultBuildExcluded } from '@/services/botWorkshop/defaultBuildExcludes';

const rules = ['workspace/repo', 'workspace/*/.git/', '/skills-repo',
  'workspace/????????-????-????-????-????????????/', 'workspace/cache/', 'logs',
  'workspace/skills-pool/.skills-repo*'];

describe('后端默认构建规则只用于展示，不是用户 literal paths', () => {
  it.each([
    ['workspace/repo', true, true],
    ['workspace/repo/src/a.ts', false, true],
    ['workspace/repo-other/a.ts', false, false],
    ['workspace/foo/.git/config', false, true],
    ['workspace/foo/bar/.git/config', false, false],
    ['workspace/12345678-abcd-abcd-abcd-123456789012/a', false, true],
    ['workspace/cache', false, false],
    ['workspace/cache/a', false, true],
    ['workspace/sub/logs/a', false, true],
    ['workspace/skills-repo/a', false, false],
    ['skills-repo/a', false, true],
    ['workspace/skills-pool/.skills-repo-v2/a', false, true],
  ])('%s directory=%s → %s', (path, directory, expected) => {
    expect(isDefaultBuildExcluded(path, directory, rules)).toBe(expected);
  });

  it('没有后端规则时不推测引擎默认值', () => {
    expect(isDefaultBuildExcluded('workspace/repo', true, [])).toBe(false);
  });
});
