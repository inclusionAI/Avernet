/**
 * bcn dialect —— A2A_DIALECT 子开关读取口钉板(spec D6;任务组 6.1)。
 * ============================================================================
 * 读取优先级与宿主主开关 switch.ts 同构(显式关 > 显式开 > 构建默认);
 * 主开关组合矩阵(§6.1 组合测试面)在 bootstrap.test.ts 的分叉缝驱动,
 * 本文件只钉单层面读数。stub 面与 switch.test.ts 同款(node env 无
 * window/localStorage,最小 stub 驱动读取路径)。
 */
import {
  A2A_DIALECT_SWITCH_KEY,
  isBcnDialectRequested,
} from '@/adapters/a2a/bcn';

const store = new Map<string, string>();
const localStorageStub = {
  getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
  setItem: (k: string, v: string) => { store.set(k, v); },
  clear: () => store.clear(),
};
(global as { window?: unknown }).window = { localStorage: localStorageStub };

describe('A2A_DIALECT 方言位读取(默认 off,与主开关同构优先级)', () => {
  beforeEach(() => store.clear());

  it('默认 off:未设置且构建期默认未注入时 false', () => {
    expect(isBcnDialectRequested()).toBe(false);
  });

  it("localStorage = 'bcn' 开(显式 opt-in)", () => {
    store.set(A2A_DIALECT_SWITCH_KEY, 'bcn');
    expect(isBcnDialectRequested()).toBe(true);
  });

  it("localStorage = 'off'/'0' 视为运行期显式关(现场回退,压过构建默认)", () => {
    store.set(A2A_DIALECT_SWITCH_KEY, 'off');
    expect(isBcnDialectRequested()).toBe(false);
    store.set(A2A_DIALECT_SWITCH_KEY, '0');
    expect(isBcnDialectRequested()).toBe(false);
  });

  it('localStorage 访问抛错时回落构建期默认而非武断全关', () => {
    const original = localStorageStub.getItem;
    localStorageStub.getItem = () => { throw new Error('denied'); };
    try {
      // jest 构建无 define 注入 → 构建期默认 undefined → off(不抛错上浮)
      expect(isBcnDialectRequested()).toBe(false);
    } finally {
      localStorageStub.getItem = original;
    }
  });
});

// 构建期 define 注入面(镜像构建放量注入 'bcn';开源核主线不注入即 off)。
// jest 不走 define 注入,用 globalThis 直接模拟 define 常量取值。
describe('A2A_DIALECT 构建期默认(define 注入面)', () => {
  const g = globalThis as { __A2A_DIALECT_DEFAULT__?: string } & Record<string, unknown>;
  beforeEach(() => { store.clear(); delete g.__A2A_DIALECT_DEFAULT__; });
  afterEach(() => { store.clear(); delete g.__A2A_DIALECT_DEFAULT__; });

  it("define='bcn' 且 localStorage 未设 → 开(镜像整包默认开)", () => {
    g.__A2A_DIALECT_DEFAULT__ = 'bcn';
    expect(isBcnDialectRequested()).toBe(true);
  });

  it("define='bcn' 但 localStorage='off' → 关(运行期显式关压过构建默认)", () => {
    g.__A2A_DIALECT_DEFAULT__ = 'bcn';
    store.set(A2A_DIALECT_SWITCH_KEY, 'off');
    expect(isBcnDialectRequested()).toBe(false);
  });

  it("define 非 'bcn'(未注入/false 形态) → 关", () => {
    g.__A2A_DIALECT_DEFAULT__ = 'false';
    expect(isBcnDialectRequested()).toBe(false);
  });
});
