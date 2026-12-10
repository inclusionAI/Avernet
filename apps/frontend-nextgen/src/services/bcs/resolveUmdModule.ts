// @sdd: UMD 模块加载与导出智能解析（方式②组件加载层，无 SDK 依赖）。
//
// 背景：引擎 loadCDNComponent 按 `exportName.split('.')` 从 window 顶层逐层取，要求
// exportName 精确匹配 UMD 全局变量名。但实际 UMD 全局名（由资产构建 vite lib.name 决定）
// 不一定与 BCS manifest / _libraryName 吐的库名一致：
//   - 当前源码 vite.config lib.name = 'bcsPanel'
//   - 线上 @alipay/bcn-panel-asset@1.1.3 UMD 头: e.BcnPanelAsset = t(...)  → 全局 BcnPanelAsset
// 故不能纯按点路径取，需"加载脚本后探测实际全局对象"（对齐 ocb @alipay/umd-loader 思路）。
//
// 策略（按 url 缓存脚本注入，全局只执行一次）：
//   1. 加载前快照 window 自有 key，加载后 diff 新增对象 → 命中即库对象
//   2. 命中的库对象上按 exportName 点路径 / 末段取组件
//   3. 若脚本已被别处加载过（diff 为空）→ 回退 window[libraryName] 点路径取
//   4. 仍无 → 遍历 window 顶层对象找含 exportName 末段的（最终兜底）
//
// 只用浏览器 API + react 类型，无内部包依赖，Open Core 安全。
import type { ComponentType } from 'react';

/** 脚本注入缓存：同 url 全局只注入一次（避免重复执行副作用）。 */
const scriptCache = new Map<string, Promise<void>>();

/** 库对象缓存：同 url 加载结果复用（空数组表示加载过但未探测到库对象）。 */
const libCache = new Map<string, Promise<Record<string, unknown>[]>>();

function injectScript(url: string): Promise<void> {
  const cached = scriptCache.get(url);
  if (cached) return cached;
  const p = new Promise<void>((resolve, reject) => {
    const script = document.createElement('script');
    script.src = url;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error(`UMD script load failed: ${url}`));
    document.head.appendChild(script);
  });
  scriptCache.set(url, p);
  return p;
}

/**
 * 值是否为 Window 型（不可作 UMD 库对象）。
 *
 * window 的命名属性会把 <iframe> 的 name/id 算作顶层 key（Object.keys(window) 可枚举到），
 * 值为跨域 frame 的 Window 代理（typeof 'object'）。盲读其任意属性会抛 SecurityError
 * （"Blocked a frame ... from accessing a cross-origin frame"），且注入脚本期间消息流
 * 渲染新 iframe 后，快照 diff 会把这类 Window 代理错认为新增的库对象——须先行排除。
 * self 在跨域 Window 允许访问白名单内，读它不抛错且恒等于自身。
 */
export function isWindowLike(value: unknown): boolean {
  if (value === (typeof window !== 'undefined' ? window : null)) return true;
  if (!value || typeof value !== 'object') return false;
  try {
    return (value as { self?: unknown }).self === value;
  } catch {
    return true; // 跨域 Window 读属性抛 SecurityError，按 Window 型处理跳过
  }
}

/**
 * 加载 UMD 脚本并探测挂到 window 的库对象（可能不止一个）。
 *
 * 探测顺序：
 * 1. 加载前快照 window key，加载后 diff 新增的非空 object（剔除 Window/iframe 型，见
 *    isWindowLike）→ 全部作为候选返回，交调用方按 exportName 逐一试行命中
 * 2. diff 为空（脚本曾加载过）→ 返回空数组（交由调用方走 window[libraryName] / 全量扫描兜底）
 */
export async function loadUmdLibrary(url: string): Promise<Record<string, unknown>[]> {
  const cached = libCache.get(url);
  if (cached) return cached;
  const p = (async () => {
    const before = new Set(Object.keys(window));
    await injectScript(url);
    const after = Object.keys(window);
    const fresh: Record<string, unknown>[] = [];
    for (const key of after) {
      if (before.has(key)) continue;
      let value: unknown;
      try {
        value = (window as unknown as Record<string, unknown>)[key];
      } catch {
        continue; // 命名属性取值锚定 iframe 等异常 key，跳过
      }
      if (!value || typeof value !== 'object' || isWindowLike(value)) continue;
      fresh.push(value as Record<string, unknown>);
    }
    return fresh;
  })();
  libCache.set(url, p);
  return p;
}

/**
 * 从给定对象按 exportName 取组件。
 *
 * - 先按点路径逐层取（如 'bcsPanel.StateMachineRunView' → obj.bcsPanel.StateMachineRunView）
 * - 再按末段取（obj.StateMachineRunView，named export 常见形态）
 */
export function pickExport(library: Record<string, unknown> | null | undefined, exportName: string): ComponentType | null {
  if (!library) return null;
  const parts = exportName.split('.');
  let cursor: unknown = library;
  for (const part of parts) {
    cursor = (cursor as Record<string, unknown> | null | undefined)?.[part];
    if (cursor === undefined) break;
  }
  if (typeof cursor === 'function' || (cursor && typeof cursor === 'object')) {
    return cursor as unknown as ComponentType;
  }
  const last = parts[parts.length - 1];
  const direct = library[last];
  if (typeof direct === 'function' || (direct && typeof direct === 'object')) {
    return direct as unknown as ComponentType;
  }
  return null;
}

/**
 * 最终兜底：遍历 window 顶层对象，找含 `exportName` 末段 key 的对象并取该导出。
 *
 * 仅在快照 diff 与 window[libraryName] 都未命中时使用；window 顶层 key 数量有限，
 * 副屏打开触发一次，性能可接受。跨域 iframe 的 Window 代理亦会混入顶层 key
 * （命名属性可枚举），对其盲读属性抛 SecurityError——按 isWindowLike 排除 +
 * 逐 key try/catch 跳过，保证扫描永不因跨域 frame 中断。
 */
export function scanWindowForExport(exportName: string): ComponentType | null {
  if (typeof window === 'undefined') return null;
  const last = exportName.split('.').pop();
  if (!last) return null;
  const w = window as unknown as Record<string, unknown>;
  for (const key of Object.keys(w)) {
    let value: unknown;
    try {
      value = w[key];
    } catch {
      continue;
    }
    if (!value || typeof value !== 'object' || isWindowLike(value)) continue;
    let found: unknown;
    try {
      found = (value as Record<string, unknown>)[last];
    } catch {
      continue; // 抛错型 getter（含跨域 Window 型值），跳过该候选
    }
    if (typeof found === 'function' || (found && typeof found === 'object')) {
      return found as unknown as ComponentType;
    }
  }
  return null;
}

/**
 * 解析 UMD 远程组件：加载脚本 + 智能探测全局对象 + 取导出。
 *
 * @param url        UMD bundle CDN URL
 * @param exportName 导出点路径（如 'bcsPanel.StateMachineRunView' 或 'StateMachineRunView'）
 * @param libraryName 库名（manifest/_libraryName，如 'bcsPanel'；与 UMD 实际全局名可能不一致）
 * @returns 组件；找不到抛 Error
 */
export async function resolveUmdComponent(
  url: string,
  exportName: string,
  libraryName?: string,
): Promise<ComponentType> {
  // 1. 加载并探测新增库对象（主路径，UMD global 名无关 manifest 库名）；
  //    UMD 执行期间页面可能给 window 同时添多个新对象，逐候选按 exportName 试取。
  const libraries = await loadUmdLibrary(url);
  for (const library of libraries) {
    const picked = pickExport(library, exportName);
    if (picked) return picked;
  }

  // 2. 脚本曾被加载过（diff 为空）→ 直接 window[libraryName] 点路径取（剔除 Window/iframe 型）
  if (libraryName && typeof window !== 'undefined') {
    const wlib = (window as unknown as Record<string, unknown>)[libraryName];
    if (wlib && typeof wlib === 'object' && !isWindowLike(wlib)) {
      const fromNamed = pickExport(wlib as Record<string, unknown>, exportName);
      if (fromNamed) return fromNamed;
    }
  }

  // 3. 全量扫描 window 顶层对象，按末段 key 兜底（覆盖 global 名为 BcnPanelAsset 等历史名）
  const scanned = scanWindowForExport(exportName);
  if (scanned) return scanned;

  throw new Error(`UMD export not found: ${exportName} (${url})`);
}
