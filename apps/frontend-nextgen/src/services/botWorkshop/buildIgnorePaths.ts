/**
 * buildIgnorePaths — 构建排除规则路径的纯逻辑（无 I/O，node 环境可测）
 *
 * 键空间约定（本模块是整套 build-ignore 数据流的唯一锚点）：
 *  - 资源树接口返回**裸路径**（相对 workspace 根，如 `config`、`.claude/skills-local`）；
 *  - build-ignore 规则为**发布物相对路径**（接入文档 §4：保留 `workspace/` 前缀，
 *    如 `workspace/cache/a.txt`）；
 *  - 两向经 `toRuleKey` 收敛到统一的规则键空间——树资源键、GET 首包 paths、POST body、
 *    保存差分全部使用规则键形态，保证 excludeTree 纯函数的前缀匹配与祖先继承自洽。
 *
 * 服务端会移除开头 `./` 与末尾 `/`（接入文档 §4）；本模块做防御性归一，后端仍是最终权威。
 */

/** 接入文档 §3：path 最长 4096 字符。 */
export const IGNORE_PATH_MAX_LENGTH = 4096;

/** 发布根前缀：与试运行预检 PUBLISH_RESOURCE_ROOT_DIR 同名根（trialPublishPreflight）。 */
export const PUBLISH_RULE_ROOT_DIR = 'workspace';

/** 归一化路径：trim 空白、剥开头 `./` 前缀（可重复）、末尾 `/` 后缀。 */
function normalizePath(rawPath: string): string {
  if (typeof rawPath !== 'string' || rawPath.length === 0) return rawPath;
  return rawPath
    .trim()
    .replace(/^(?:\.\/)+/, '')
    .replace(/\/+$/, '');
}

/**
 * 服务端 path 归一：仅 trim 与剥 `./`、末尾 `/`，不改字符集、不解析 `.`/`..` 段——
 * 这些由后端校验并返回明确 message，前端在归一层拦截会吞掉后端预警（口径对齐老版
 * normalizeIgnorePath 注释）。
 */
export function normalizeServerIgnorePath(rawPath: string): string {
  return normalizePath(rawPath);
}

/**
 * canonical 规则键：裸资源路径补 `workspace/` 前缀；已带前缀的原样保留（幂等）。
 * 空串原样返回（根目录不含 `workspace` 段语义，由调用方跳过）。
 */
export function toRuleKey(resourcePath: string): string {
  const normalized = normalizePath(resourcePath);
  if (normalized === '') return '';
  if (normalized === PUBLISH_RULE_ROOT_DIR || normalized.startsWith(`${PUBLISH_RULE_ROOT_DIR}/`)) {
    return normalized;
  }
  return `${PUBLISH_RULE_ROOT_DIR}/${normalized}`;
}

/**
 * POST 前置校验（接入文档 §4 的可前端判段）：非空、归一后 ≤4096、非绝对路径、
 * 无空段与 `.`/`..` 穿越。通配符等其余非法形态由后端 409 兜底，前端不重复拦截。
 */
export function isValidIgnoreRulePath(rulePath: string): boolean {
  const normalized = normalizePath(rulePath);
  if (normalized === '' || normalized.length > IGNORE_PATH_MAX_LENGTH) return false;
  if (normalized.startsWith('/') || normalized.includes('\\')) return false;
  return normalized.split('/').every((segment) => segment !== '' && segment !== '.' && segment !== '..');
}

/**
 * 保存差分：saved → target 的串行操作序列原料（先 add 后 remove，与老版同序）。
 * 输入均为规则键；diff 前经 normalizeServerIgnorePath 归一。
 */
export function diffIgnorePaths(
  saved: readonly string[],
  target: readonly string[],
): { toAdd: string[]; toRemove: string[] } {
  // Set 按首现序迭代：既保序又去重（重复 path 不会产生重复操作）
  const savedSet = new Set(saved.map(normalizeServerIgnorePath));
  const targetSet = new Set(target.map(normalizeServerIgnorePath));
  const toAdd = [...targetSet].filter((ruleKey) => !savedSet.has(ruleKey));
  const toRemove = [...savedSet].filter((ruleKey) => !targetSet.has(ruleKey));
  return { toAdd, toRemove };
}

/** 脏判定：差分非空（sorted-diff 语义，与老版 isDirty 等价）。 */
export function isDirtyIgnorePaths(saved: readonly string[], target: readonly string[]): boolean {
  const { toAdd, toRemove } = diffIgnorePaths(saved, target);
  return toAdd.length + toRemove.length > 0;
}
