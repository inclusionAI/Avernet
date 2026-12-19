/** @jest-environment jsdom */
// 修复回归锁：window 的命名属性会把（跨域）iframe 的 name/id 算作 Object.keys(window) 顶层
// key（值为 Window 代理，typeof 'object'）。UMD 探测的快照 diff 与兜底扫描若盲读其属性，
// 会抛 SecurityError（"Failed to read a named property 'X' from 'Window': Blocked a frame ...
// from accessing a cross-origin frame"），副屏直接展示该跨域报错而非真实加载失败原因。
// 实锁现场：rpp-prod.YofaAgentCanvas 副屏 CDN 回填后，兜底扫描读到跨域 iframe 抛上述错误。
import { isWindowLike, scanWindowForExport } from '@/services/bcs/resolveUmdModule';

/** 模拟跨域 iframe 的 Window 代理可构造部分：self 恒等于自身（跨域白名单内可读）。 */
function fakeWindowProxy(): Record<string, unknown> {
  const fake: Record<string, unknown> = { YofaAgentCanvas: 'should-not-be-read' };
  fake.self = fake;
  fake.window = fake;
  fake.parent = fake;
  return fake;
}

describe('isWindowLike：Window / iframe 代理识别', () => {
  it('window 自身与 self===self 的 Window 代理判定为 Window 型', () => {
    expect(isWindowLike(window)).toBe(true);
    expect(isWindowLike(fakeWindowProxy())).toBe(true);
  });

  it('普通对象 / null / undefined 判定为非 Window 型', () => {
    expect(isWindowLike({ YofaAgentCanvas: () => null })).toBe(false);
    expect(isWindowLike({ self: 'not-window' })).toBe(false);
    expect(isWindowLike(null)).toBe(false);
    expect(isWindowLike(undefined)).toBe(false);
  });
});

describe('scanWindowForExport：遍历含跨域 iframe 顶格 key 时不抛 SecurityError', () => {
  const CanvasView = () => null;
  let cleanup: Array<() => void> = [];

  beforeEach(() => {
    cleanup = [];
  });
  afterEach(() => {
    cleanup.forEach((fn) => fn());
  });

  /** 在 window 顶格挂 key（登记清理）。getter 型描述符不含 value/writable。 */
  function plant(key: string, value: unknown, options?: { get?: () => unknown }): void {
    Object.defineProperty(window, key, options?.get
      ? { configurable: true, enumerable: true, get: options.get }
      : { value, configurable: true, enumerable: true });
    cleanup.push(() => { try { delete (window as unknown as Record<string, unknown>)[key]; } catch { /* noop */ } });
  }

  it('同 key 命中真实库导出，前序 Window 型值被跳过且其属性不被盲读', () => {
    const frame = fakeWindowProxy();
    // 跨域代理若被盲读会污染结果/抛错——用 getter 断言它从未被访问。
    let frameUnread = true;
    Object.defineProperty(frame, 'YofaAgentCanvas', {
      get() {
        frameUnread = false;
        throw new Error('Blocked a frame ... accessing a cross-origin frame');
      },
    });
    plant('zz-evil-frame', frame);
    plant('YofaSDK', { YofaAgentCanvas: CanvasView });
    expect(scanWindowForExport('rpp-prod.YofaAgentCanvas')).toBe(CanvasView);
    expect(frameUnread).toBe(true);
  });

  it('抛错型顶层 getter（模拟跨域命名属性取值异常）不影响其余候选命中', () => {
    plant('zz-throwing-frame', undefined, {
      get() {
        throw new Error("Blocked a frame with origin 'https://dev.alipay.com:8004' ...");
      },
    });
    plant('YofaSDK', { YofaAgentCanvas: CanvasView });
    expect(scanWindowForExport('rpp-prod.YofaAgentCanvas')).toBe(CanvasView);
  });

  it('无任何候选命中：返回 null（交由调用方抛统一的 UMD export not found）', () => {
    plant('zz-evil-frame', fakeWindowProxy());
    plant('YofaSDK', { OtherView: CanvasView });
    expect(scanWindowForExport('rpp-prod.YofaAgentCanvas')).toBeNull();
  });
});
