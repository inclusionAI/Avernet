/**
 * 设备级失败重试功能开关 canary（service-bot-retry-failed-devices）。
 *
 * 2026-12-15 联调发现服务端问题曾整体隐藏「重试失败设备」入口；2026-12-16
 * 服务端修复后恢复展示。交互回归（PublishProgressModal.deviceRetry.test.tsx）
 * 与本 canary 现同为恢复态；若需再暂停，改 feature 文件 + 本断言。
 */
import { deviceRetryEnabled } from '@/components/BotWorkshop/deviceRetryFeature';

test('功能恢复期：设备重试入口恢复展示（deviceRetryEnabled=true）', () => {
  expect(deviceRetryEnabled).toBe(true);
});
