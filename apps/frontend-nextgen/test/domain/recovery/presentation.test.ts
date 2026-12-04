import { recoveryListStatus, recoveryStatus } from '@/domain/recovery/presentation';
import type { RecoveryTask } from '@/domain/recovery/types';

it.each([
  ['completed', 'owner_handoff', 'not_recovered', 'assess', '已转交 Owner', 'warning'],
  ['completed', 'mcp_permission_required', 'unknown', 'assess', '已转交 Owner', 'warning'],
  ['completed', 'target_unavailable', 'unknown', 'assess', '目标不可用', 'neutral'],
  ['completed', 'no_recovery_needed', 'unknown', 'assess', '无需自愈', 'neutral'],
  ['completed', 'user_continued', 'unknown', 'assess', '已让路', 'purple'],
  ['completed', undefined, 'recovered', 'verify', '已结束', 'neutral'],
  ['completed', undefined, 'unknown', 'verify', '已结束', 'neutral'],
  ['failed', undefined, 'not_recovered', 'verify', '处理结束', 'warning'],
  ['failed', undefined, 'unknown', 'apply', '失败', 'error'],
] as const)(
  'uses the same process status in list and detail: %s / %s / %s',
  (status, completionReason, effect, phase, label, tone) => {
    const expected = { label, tone };
    expect(recoveryListStatus({ status, completionReason, effect, phase })).toEqual(expected);
    expect(recoveryStatus({ status, completionReason, phase, judgment: { effect } } as RecoveryTask)).toEqual(expected);
  },
);
