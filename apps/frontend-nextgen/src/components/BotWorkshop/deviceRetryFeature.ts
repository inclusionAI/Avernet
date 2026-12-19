/**
 * 设备级失败重试功能开关（service-bot-retry-failed-devices）。
 *
 * 2026-12-15 联调发现服务端问题先整体隐藏受理入口；2026-12-16 服务端
 * 已修复，翻回 true 恢复展示（弹窗内「重试失败设备」按钮重新露出）。
 * 交互回归测试经 jest.mock 置 true 保持全链覆盖，canary 测试
 * （deviceRetryFeature.test.ts）锁定当前恢复态。
 */
export const deviceRetryEnabled = true;
