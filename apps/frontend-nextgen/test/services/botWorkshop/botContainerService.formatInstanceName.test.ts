import { formatInstanceName } from '@/services/botWorkshop/botContainerService';
import { describe, expect, test } from '@jest/globals';

describe('formatInstanceName 实例展示名派生', () => {
  test('标准 DEVICE- 前缀逻辑 id 派生 instance-尾6-倒数7-10', () => {
    // 与老前端样例对齐：device_uuid 尾 10 位为 08c9a618da → instance-a618da-08c9
    expect(formatInstanceName('DEVICE-e1799351da74463db05399d708c9a618da')).toBe(
      'instance-a618da-08c9',
    );
    expect(formatInstanceName('DEVICE-e1799351da74463db05399d7ca1be1e4')).toBe(
      'instance-1be1e4-d7ca',
    );
  });

  test('恰好 10 位的 id 派生出全量名称', () => {
    expect(formatInstanceName('08c9a618da')).toBe('instance-a618da-08c9');
  });

  test('短串退化行为与老前端一致（slice 天然截短，无守卫）', () => {
    expect(formatInstanceName('abc')).toBe('instance-abc-');
    expect(formatInstanceName('')).toBe('instance--');
  });
});
