import { isGlobSessionNamePattern, matchesSessionNamePattern } from '@/domain/conversation/sessionNamePattern';
import { describe, expect, it } from '@jest/globals';

describe('matchesSessionNamePattern', () => {
  it('未输入模式时不匹配任何会话，避免把空输入当成全选', () => {
    expect(matchesSessionNamePattern('tmp-a', '')).toBe(false);
    expect(matchesSessionNamePattern('tmp-a', '   ')).toBe(false);
  });

  it('普通片段按大小写不敏感的子串匹配', () => {
    expect(matchesSessionNamePattern('tmp-a-session', 'tmp-')).toBe(true);
    expect(matchesSessionNamePattern('TMP-A-SESSION', 'tmp-')).toBe(true);
    expect(matchesSessionNamePattern('abc-tmp-xyz', 'tmp-')).toBe(true);
    expect(matchesSessionNamePattern('normal-chat', 'tmp-')).toBe(false);
  });

  it('包含 * 时按整名 glob 匹配', () => {
    expect(matchesSessionNamePattern('tmp-a', 'tmp-*')).toBe(true);
    expect(matchesSessionNamePattern('tmp-', 'tmp-*')).toBe(true);
    expect(matchesSessionNamePattern('a-tmp-b', 'tmp-*')).toBe(false);
    expect(matchesSessionNamePattern('foo-tmp-bar', '*tmp*')).toBe(true);
  });

  it('包含 ? 时只匹配单个字符', () => {
    expect(matchesSessionNamePattern('tmp-a', 'tmp-?')).toBe(true);
    expect(matchesSessionNamePattern('tmp-ab', 'tmp-?')).toBe(false);
  });

  it('把正则元字符当作字面量处理', () => {
    expect(matchesSessionNamePattern('tmp.[x]', 'tmp.[x]')).toBe(true);
    expect(matchesSessionNamePattern('tmp.ax', 'tmp.[x]')).toBe(false);
  });

  it('isGlobSessionNamePattern 只在 * 或 ? 存在时为真', () => {
    expect(isGlobSessionNamePattern('tmp-')).toBe(false);
    expect(isGlobSessionNamePattern('tmp-*')).toBe(true);
    expect(isGlobSessionNamePattern('tmp-?')).toBe(true);
  });
});
