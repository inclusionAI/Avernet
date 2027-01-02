import { useEffect, useState } from 'react'
import { guardianRsiApi, type GuardianRepairEpisodeDetail } from '../api/guardian-rsi'
import type { GuardianRsiExperimentView } from '../api/guardian-rsi-experiment'

type Pairs = GuardianRsiExperimentView['pairedComparison']['pairs']
const outcomeLabel = { 'candidate-win': 'candidate 胜', 'baseline-win': 'baseline 胜', tie: '平局' }

function EpisodeDetail({ id, workflowId }: { id: string; workflowId: string | null }) {
  const [detail, setDetail] = useState<GuardianRepairEpisodeDetail | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    // Resolve IDs via the authenticated client; never follow a URL in Episode evidence.
    void guardianRsiApi.getEpisode(id, workflowId === null ? { scope: 'all' } : { workflowId })
      .then(({ episode }) => {
        if (episode.episodeId !== id || (workflowId !== null && episode.workflowId !== workflowId)) {
          throw new Error('详情与当前查询范围不符')
        }
        if (active) setDetail(episode)
      })
      .catch(cause => { if (active) setError(cause instanceof Error ? cause.message : String(cause)) })
    return () => { active = false }
  }, [id, workflowId])
  if (error) return <p role="alert">无法读取 Episode 详情：{error}</p>
  if (!detail) return <p role="status">正在读取 Episode 详情…</p>
  return <dl aria-label="配对 Episode 详情" className="mt-2 grid gap-2 sm:grid-cols-2">
    <div><dt>Episode</dt><dd>{detail.episodeId}</dd></div>
    <div><dt>Workflow / Node</dt><dd>{detail.workflowId} / {detail.nodeId}</dd></div>
    <div><dt>结算结果</dt><dd>{detail.resolution}</dd></div>
    <div><dt>失败签名</dt><dd className="break-all">{detail.failureSignature}</dd></div>
  </dl>
}

export default function GuardianRsiPairEvidence({ pairs, workflowId }: { pairs: Pairs; workflowId: string | null }) {
  const [selected, setSelected] = useState<string | null>(null)
  if (!pairs?.length) return <p className="mt-3 text-xs text-muted-foreground">{pairs ? '当前范围没有可比较的已结算配对。' : '此服务版本未提供逐对证据。'}</p>
  return <details className="mt-3 rounded-xl border border-input p-3 text-sm">
    <summary className="cursor-pointer font-medium">查看 {pairs.length} 组配对证据</summary>
    <p className="my-2 text-xs text-muted-foreground">下列两条已结算 Episode 实际计入这一组的胜负；点击 ID 可读取脱敏详情。</p>
    <div className="max-h-80 overflow-auto"><table className="w-full text-left text-xs">
      <caption className="sr-only">实验配对明细</caption>
      <thead><tr>{['配对键', 'baseline Episode', 'candidate Episode', '观察结果'].map(label => <th scope="col" key={label} className="p-1">{label}</th>)}</tr></thead>
      <tbody>{pairs.map(pair => <tr key={pair.pairKey} className="border-t border-input">
        <th scope="row" className="break-all p-1 text-left font-mono font-normal">{pair.pairKey}</th>
        {([['baseline', pair.baselineEpisodeId], ['candidate', pair.candidateEpisodeId]] as const).map(([arm, id]) => <td key={arm} className="p-1"><button type="button" className="break-all text-primary underline" aria-pressed={selected === id} aria-label={`${arm} Episode: ${id}`} onClick={() => setSelected(id === selected ? null : id)}>{id}</button></td>)}
        <td className="whitespace-nowrap p-1">{outcomeLabel[pair.outcome]}</td>
      </tr>)}</tbody>
    </table></div>
    {selected !== null && <EpisodeDetail key={selected} id={selected} workflowId={workflowId} />}
  </details>
}
