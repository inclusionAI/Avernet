import { getCapabilities } from '@/capabilities';

/**
 * 性能打点 facade（对齐 Tracert/points 范式）：业务代码只声明语义键，
 * 不直取 capability。空跑零成本（Open Core no-op），失败零外溢（吞错）。
 *
 * 消费语义：
 *   markRequestReady(key) —— 核心数据"真的可用"时调（含空列表成功；失败也回执，
 *                            page_ready 判 failed 而非永远 pending）；
 *   markElementReady(key) —— 核心元素挂载/渲染就绪时调。
 * 键位词表由内部 overlay 的 page_ready 契约集（PAGE_CONTRACTS）定义，
 * open 侧只报事实、不持有"go/no-go"判定权。
 */
export function markRequestReady(key: string): void {
  try {
    getCapabilities().perfTelemetry.markRequestReady(key);
  } catch {
    /* 打点绝不影响业务主流程 */
  }
}

export function markElementReady(key: string): void {
  try {
    getCapabilities().perfTelemetry.markElementReady(key);
  } catch {
    /* 打点绝不影响业务主流程 */
  }
}
