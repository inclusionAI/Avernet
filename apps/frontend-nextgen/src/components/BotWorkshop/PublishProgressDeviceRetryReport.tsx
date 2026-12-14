import type { DeviceRetryFailedResult, DeviceRetrySkipped } from '@/domain/botEditor';

/** MANUAL_RETRY_EXHAUSTED 不固定翻译为「次数已用完」——它也可能对应工作流有效期等上游
 * 限制（interaction.md §4）；统一提示「当前设备不满足手动重试条件」并保留原始原因。 */
function formatDeviceRetrySkipReason(reason: DeviceRetrySkipped): string {
  const label = reason.deviceUuid ?? (reason.recordId !== undefined ? `记录 ${reason.recordId}` : '设备');
  const cause = reason.message ? `（${reason.message}）` : '';
  if ((reason.errorCode ?? '').toUpperCase() === 'MANUAL_RETRY_EXHAUSTED') {
    return `${label}：当前设备不满足手动重试条件${cause}`;
  }
  return `${label}：${reason.errorCode ?? '未知原因'}${cause}`;
}

/** 最近一次设备重试受理结果 footer（service-bot-retry-failed-devices）。
 *  refused 不入库——仅 toast 固定拒绝文案，因此 report 为空直接不渲染。 */
export function PublishProgressDeviceRetryReport({ report }: { report?: DeviceRetryFailedResult }) {
  if (!report) return null;
  return (
    <div className="px-6 pb-4">
      <p className="m-0 text-xs text-muted-foreground">
        设备重试受理：{report.acceptedCount} 台已受理
        {report.skippedCount > 0 ? `，${report.skippedCount} 台未受理` : ''}
        {report.maxManualRetries !== undefined ? `；每台设备累计重试上限 ${report.maxManualRetries} 次` : ''}
      </p>
      {report.skipped.length > 0 ? (
        <ul className="mt-1.5 mb-0 list-none space-y-0.5 pl-0 text-xs text-muted-foreground">
          {report.skipped.slice(0, 10).map((reason) => (
            <li key={`${reason.recordId ?? ''}${reason.deviceUuid ?? ''}`}>
              {formatDeviceRetrySkipReason(reason)}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
