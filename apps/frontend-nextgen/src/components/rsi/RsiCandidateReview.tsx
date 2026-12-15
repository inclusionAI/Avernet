import { Button } from '@/components/ui/Button';
import { Textarea } from '@/components/ui/Textarea';
import { getGenomeDrift, getGenomePromotion, getGenomeRefs, reviewRsiCandidate,
  type RsiCandidate, type RsiReview, type RsiRun } from '@/services/rsi/service';
import type { RsiScope } from '@/types/rsi';
import { useState } from 'react';

export function RsiCandidateReview({ scope, run, candidate, ready, busy, act }: {
  scope: RsiScope; run: RsiRun; candidate: RsiCandidate; ready: boolean; busy: boolean;
  act: (fn: () => Promise<void>) => Promise<void>;
}) {
  const [reason, setReason] = useState('');
  const [receipt, setReceipt] = useState<RsiReview | null>(null);
  const [status, setStatus] = useState('');
  const saved = run.review ?? receipt;
  async function submit(decision: 'approve' | 'reject') {
    const result = await reviewRsiCandidate(scope, run.id, { decision, reason: saved?.reason ?? reason.trim(),
      revision: candidate.revision, expected_parent: run.parent_revision });
    setReceipt(result.review);
    if (result.promotion) setStatus(`晋升状态：${result.promotion.status}；Apply：${result.promotion.apply_id ?? '尚未确认'}`);
  }
  async function check() {
    if (!saved?.authorization_id) return;
    setStatus('正在读取晋升和当前 Bot 状态…');
    try {
      const [promotion, refs, observation] = await Promise.all([getGenomePromotion(scope, saved.authorization_id),
        getGenomeRefs(scope), getGenomeDrift(scope)]);
      const active = refs.refs.find((r) => r.name === 'active');
      setStatus(`晋升状态：${promotion.status}；Apply：${promotion.apply_id ?? '尚未确认'}；当前 active：${active?.revision ?? '无'}；现场漂移：${observation.drift ? '有' : '未观察到'}。`);
    } catch (error) {
      setStatus('尚未确认晋升或现场状态。批准记录不代表 Apply 已启动或已生效。');
      throw error;
    }
  }
  if (saved) return <div className="space-y-1 text-sm">
    <p>Owner 已{saved.decision === 'reject' ? '拒绝，不启动 Apply' : '批准'}：{saved.reason}</p>
    {saved.authorization_id && <>
      <p className="break-all">授权编号：{saved.authorization_id}。批准不是生效回执。</p>
      <Button disabled={busy} onClick={() => void act(check)}>核对晋升、active 和现场漂移</Button>
      <Button variant="outline" disabled={busy || !ready} onClick={() => void act(() => submit('approve'))}>按原授权重试（不重复 Apply）</Button>
      <p role="status">{status}</p>
    </>}
  </div>;
  return <div className="space-y-2 text-sm">
    <label className="block">Owner 审批理由（必填）
      <Textarea value={reason} maxLength={1000} disabled={busy} onChange={(e) => setReason(e.target.value)} />
    </label>
    <p>批准会通过平台 Apply 交付完整候选版本，可能重启 Bot；拒绝不会改变 active。决定不可更改。</p>
    <Button disabled={busy || !ready || !reason.trim() || candidate.verdict !== 'improved'}
      onClick={() => void act(() => submit('approve'))}>批准并启动 Apply</Button>
    <Button variant="outline" disabled={busy || !reason.trim()}
      onClick={() => void act(() => submit('reject'))}>拒绝候选</Button>
  </div>;
}
