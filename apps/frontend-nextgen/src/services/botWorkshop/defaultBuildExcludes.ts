/** Read-only rsync exclude patterns supplied by Backend; never add these to user paths. */
function patternRegex(pattern: string): RegExp {
  const anchored = pattern.startsWith('/') || pattern.replace(/\/$/, '').includes('/');
  const value = pattern.replace(/^\//, '').replace(/\/$/, '');
  let source = '';
  for (let index = 0; index < value.length; index += 1) {
    const char = value[index];
    if (char === '*') {
      if (value[index + 1] === '*') {
        while (value[index + 1] === '*') index += 1;
        if (value[index + 1] === '/') {
          source += '(?:.*/)?';
          index += 1;
        } else source += '.*';
      } else source += '[^/]*';
    } else if (char === '?') source += '[^/]';
    else if (char === '[') {
      const end = value.indexOf(']', index + 1);
      if (end > index + 1) {
        const body = value.slice(index + 1, end).replace(/^!/, '^');
        source += `(?!/)[${body}]`;
        index = end;
      } else source += '\\[';
    } else if (char === '\\' && index + 1 < value.length) {
      index += 1;
      source += value[index].replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    } else source += char.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }
  return new RegExp(`${anchored ? '^' : '(?:^|/)'}${source}$`);
}

export function isDefaultBuildExcluded(
  rawPath: string,
  isDirectory: boolean,
  patterns: readonly string[],
): boolean {
  const parts = rawPath.replace(/^\.\//, '').replace(/^\/+|\/+$/g, '').split('/');
  return patterns.some((pattern) => {
    if (!pattern) return false;
    try {
      const regex = patternRegex(pattern);
      // Excluding a directory also excludes its descendants. Do not match a file to a dir-only rule.
      return parts.some((_, index) => {
        const directory = index < parts.length - 1 || isDirectory;
        return (!pattern.endsWith('/') || directory) && regex.test(parts.slice(0, index + 1).join('/'));
      });
    } catch {
      // An unsupported UI pattern must not invent a default exclusion or alter user rules.
      return false;
    }
  });
}
