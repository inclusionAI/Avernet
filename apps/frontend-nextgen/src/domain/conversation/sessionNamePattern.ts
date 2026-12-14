/**
 * 历史会话按名称批量清理的匹配规则。
 *
 * 用户输入的是“临时文件夹样式”的名称片段（如 `tmp-`），因此：
 * - 未包含通配符时按大小写不敏感的**子串**匹配（`tmp-` 命中 `tmp-abc`、`a-tmp-b`）；
 * - 包含 `*` 或 `?` 时按**整名 glob** 匹配（`tmp-*` 命中 `tmp-abc`，`tmp-?` 只命中单字符后缀）；
 * - 空模式永不匹配，避免把“未输入”误当作“匹配全部”而误删。
 *
 * 该函数只做纯文本判断，不读取 Store / 网络，便于独立覆盖边界。
 */

const REGEX_META = /[.*+?^${}()|[\]\\]/g;

function escapeRegExp(value: string): string {
  return value.replace(REGEX_META, '\\$&');
}

/** 是否按 glob 语义解释模式（含 `*` 或 `?`）。 */
export function isGlobSessionNamePattern(pattern: string): boolean {
  return /[*?]/.test(pattern);
}

/** 把 glob 模式编译成大小写不敏感的整名正则；仅供本模块内部使用。 */
function compileGlob(pattern: string): RegExp {
  const source = pattern
    .split('')
    .map((char) => {
      if (char === '*') return '.*';
      if (char === '?') return '.';
      return escapeRegExp(char);
    })
    .join('');
  return new RegExp(`^${source}$`, 'i');
}

/** 判断会话标题是否命中用户输入的模糊名称模式；空模式恒为 false。 */
export function matchesSessionNamePattern(title: string, pattern: string): boolean {
  const normalizedPattern = pattern.trim();
  if (!normalizedPattern) return false;
  const normalizedTitle = title ?? '';
  if (isGlobSessionNamePattern(normalizedPattern)) {
    return compileGlob(normalizedPattern).test(normalizedTitle);
  }
  return normalizedTitle.toLowerCase().includes(normalizedPattern.toLowerCase());
}
