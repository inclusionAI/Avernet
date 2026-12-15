/**
 * 设备级失败重试功能开关 canary（service-bot-retry-failed-devices）。
 *
 * 2026-12-15 联调发现服务端问题，「重试失败设备」入口整体隐藏
 * （PublishProgressModal 经 deviceRetryEnabled 门控）。交互回归
 * （PublishProgressModal.deviceRetry.test.tsx）以 jest.mock 置 true 保
 * 持对全链路的覆盖；本文件锁定线上真实值为 false，
 * 防止隐藏态被无声改回。恢复上线时改 feature 文件 + 本断言。
 */
import { deviceRetryEnabled } from '@/components/BotWorkshop/deviceRetryFeature';

test('功能暂停期：设备重试入口保持隐藏（deviceRetryEnabled=false）', () => {
  expect(deviceRetryEnabled).toBe(false);
});
