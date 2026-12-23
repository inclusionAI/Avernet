/**
 * bcn/dialect.ts —— A2A_DIALECT 子开关读取口(spec D6;任务组 6.1)。
 * ============================================================================
 * 读法与宿主主开关 switch.ts(A2A_CHAT_CLIENT)同构:显式关 > 显式开 >
 * 构建默认;差一层组合——主开关仍是总闸,关即全 v3,方言位只在主开关开
 * 了之后决定「新传输走哪条」。组合消费点在宿主 bootstrap.ts 的工厂缝隙
 * 分叉(任务组 6.3):主开关的读取由 switch.ts 独占(bcn/ 是自持 island,
 * 组合布尔经 bootstrap 注入/direct read 进来,不越界上引宿主文件)。
 *
 * 读取优先级(高→低):
 * 1. localStorage 'bcn' —— 运行期人工开通;'off'/'0' —— 运行期显式关
 *    (现场回退位,压过构建期默认,照抄主开关 '0' 语义);
 * 2. 构建期 define __A2A_DIALECT_DEFAULT__('bcn' 即整包默认开——镜像
 *    构建/放量注入;define 的 config 接线随内源镜像放量落位(任务 9.1),
 *    开源核主线构建不注入即保持 off);
 * 3. 两级皆无 → off(主线现状,零行为变化)。
 */
export const A2A_DIALECT_SWITCH_KEY = 'A2A_DIALECT';

declare const __A2A_DIALECT_DEFAULT__: string | undefined;

/** 方言位是否点名 BCN 0.2 路径(主开关组合前的单层面读数)。 */
export function isBcnDialectRequested(): boolean {
  try {
    if (typeof window !== 'undefined') {
      const v = window.localStorage.getItem(A2A_DIALECT_SWITCH_KEY);
      if (v === 'bcn') return true;
      if (v === 'off' || v === '0') return false;
    }
  } catch {
    // storage 不可用(隐私模式等)→ 落到构建期默认,不武断全关(同主开关)
  }
  try {
    const buildDefault =
      typeof __A2A_DIALECT_DEFAULT__ === 'undefined'
        ? undefined
        : __A2A_DIALECT_DEFAULT__;
    return buildDefault === 'bcn';
  } catch {
    return false;
  }
}
