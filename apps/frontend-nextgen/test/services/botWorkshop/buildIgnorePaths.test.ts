/**
 * buildIgnorePaths 纯逻辑测试（node 环境，无 I/O）
 * 覆盖：规则键归一（裸路径补 workspace/ 前缀 / 幂等）、服务端 path 归一、
 * 前置校验（长度/绝对路径/穿越段）、保存差分与脏判定。
 */
import {
  IGNORE_PATH_MAX_LENGTH,
  diffIgnorePaths,
  isDirtyIgnorePaths,
  isValidIgnoreRulePath,
  normalizeServerIgnorePath,
  toRuleKey,
} from '@/services/botWorkshop/buildIgnorePaths';

describe('normalizeServerIgnorePath', () => {
  it('trim 空白并剥开头的 ./ 与末尾 /（可重复）', () => {
    expect(normalizeServerIgnorePath('  workspace/cache/  ')).toBe('workspace/cache');
    expect(normalizeServerIgnorePath('././workspace/x/')).toBe('workspace/x');
    expect(normalizeServerIgnorePath('a/b///')).toBe('a/b');
  });

  it('空串与非法输入原样返回，不报错', () => {
    expect(normalizeServerIgnorePath('')).toBe('');
  });
});

describe('toRuleKey', () => {
  it('裸资源路径补 workspace/ 前缀（资源树 fixture 形态）', () => {
    expect(toRuleKey('config')).toBe('workspace/config');
    expect(toRuleKey('.claude/skills-local')).toBe('workspace/.claude/skills-local');
    expect(toRuleKey('a/b/c.txt')).toBe('workspace/a/b/c.txt');
  });

  it('已带 workspace/ 前缀的规则形态原样保留（幂等，GET 回读不变形）', () => {
    expect(toRuleKey('workspace/cache')).toBe('workspace/cache');
    expect(toRuleKey('workspace/cache/a.txt')).toBe('workspace/cache/a.txt');
    expect(toRuleKey('workspace')).toBe('workspace');
  });

  it('空串（根标记）原样返回', () => {
    expect(toRuleKey('')).toBe('');
  });
});

describe('isValidIgnoreRulePath', () => {
  it('合法发布物相对路径通过', () => {
    expect(isValidIgnoreRulePath('workspace/cache')).toBe(true);
    expect(isValidIgnoreRulePath('workspace/cache/a b.txt')).toBe(true);
  });

  it('拒绝空路径、绝对路径、反斜杠与空/./.. 段', () => {
    expect(isValidIgnoreRulePath('')).toBe(false);
    expect(isValidIgnoreRulePath('/workspace/cache')).toBe(false);
    expect(isValidIgnoreRulePath('workspace\\cache')).toBe(false);
    expect(isValidIgnoreRulePath('workspace//cache')).toBe(false);
    expect(isValidIgnoreRulePath('workspace/../cache')).toBe(false);
    expect(isValidIgnoreRulePath('workspace/./cache')).toBe(false);
  });

  it('拒绝超过 4096 字符的路径', () => {
    const long = `workspace/${'a'.repeat(IGNORE_PATH_MAX_LENGTH)}`;
    expect(long.length).toBeGreaterThan(IGNORE_PATH_MAX_LENGTH);
    expect(isValidIgnoreRulePath(long)).toBe(false);
  });
});

describe('diffIgnorePaths', () => {
  it('target 新增 → toAdd；saved 独有 → toRemove；无差分为空', () => {
    const saved = ['workspace/a', 'workspace/b'];
    expect(diffIgnorePaths(saved, ['workspace/a', 'workspace/c'])).toEqual({
      toAdd: ['workspace/c'],
      toRemove: ['workspace/b'],
    });
    expect(diffIgnorePaths(saved, [...saved])).toEqual({ toAdd: [], toRemove: [] });
  });

  it('diff 前对两侧做服务端归一（./前缀、末尾 /、空白不产生假差分）', () => {
    expect(
      diffIgnorePaths([' workspace/a/ '], ['./workspace/a']),
    ).toEqual({ toAdd: [], toRemove: [] });
  });

  it('重复路径不产生重复操作', () => {
    const { toAdd, toRemove } = diffIgnorePaths(['workspace/a'], ['workspace/c', 'workspace/c']);
    expect(toAdd).toEqual(['workspace/c']);
    expect(toRemove).toEqual(['workspace/a']);
  });
});

describe('isDirtyIgnorePaths', () => {
  it('差分非空为脏，一致为净', () => {
    expect(isDirtyIgnorePaths(['workspace/a'], ['workspace/a'])).toBe(false);
    expect(isDirtyIgnorePaths([], ['workspace/a'])).toBe(true);
    expect(isDirtyIgnorePaths(['workspace/a'], [])).toBe(true);
  });
});
