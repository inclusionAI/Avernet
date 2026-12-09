import type { RecoverySummary } from '../../../types/monitoring';
import { recoveryProgress } from './session-recovery/recoveryProgress';

export function RecoveryProgress({ summary, recoveryEnabled }: { summary?: RecoverySummary; recoveryEnabled?: boolean }) {
  const progress = summary?.kind === 'task' ? recoveryProgress(summary.status, summary.effect, summary.completionReason)
    : summary?.kind === 'unavailable' ? { label: '暂不可用', tone: 'neutral' }
    : summary?.kind === 'none' && recoveryEnabled === false ? { label: '未开启自愈', tone: 'neutral' } : null;
  return <span className="diagnosis-progress"><span className="diagnosis-badge-label">自愈进展：</span>
    {progress ? <span className={`diagnosis-badge ${progress.tone}`}>{progress.label}</span> : '—'}
  </span>;
}
