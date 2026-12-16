/**
 * 设备级失败重试功能开关（service-bot-retry-failed-devices）。
 *
 * 2026-12-15 联调发现该功能服务端仍有问题，受理入口先整体隐藏（弹窗内
 * 「重试失败设备」按钮不再露出），提交链/受理窗口/分流逻辑全部保留，
 * 恢复上线时把本开关改回 true 即可。交互回归测试经 jest.mock 置 true
 * 覆盖，另有 canary 测试（deviceRetryFeature.test.ts）锁定当前隐藏态。
 */
export const deviceRetryEnabled = false;
