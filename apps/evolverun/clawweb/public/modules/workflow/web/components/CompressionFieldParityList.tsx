import { useId } from 'react'
import type { CompressionFieldParity } from '../../shared/compression-field-parity'

const statuses = {
  match: { label: '一致', indicator: 'bg-success' },
  mismatch: { label: '不一致', indicator: 'bg-destructive' },
  unavailable: { label: '无法核对', indicator: 'bg-muted-foreground' },
} satisfies Record<CompressionFieldParity['status'], { label: string; indicator: string }>

const layerLabels = {
  structured: '压缩后的结构化值',
  prompt: '构建器序列化字段',
  finalRequest: '宿主主请求',
} satisfies Record<CompressionFieldParity['missingLayers'][number], string>

export function CompressionFieldParityList({ fields }: { fields: CompressionFieldParity[] }) {
  const headingId = useId()
  const scopeId = useId()
  return (
    <section aria-labelledby={headingId} aria-describedby={scopeId} className="mt-3 rounded-xl border border-input bg-card p-3">
      <h5 id={headingId} className="text-xs font-semibold text-foreground">关键字段一致性</h5>
      <p id={scopeId} className="mt-1 text-xs text-muted-foreground">
        仅比较压缩后的结构化值 → 构建器序列化字段 → 宿主主请求；不核对压缩前源值，也不确认模型提供方是否收到请求。
      </p>
      <ul role="list" className="mt-2 space-y-2">
        {fields.map(({ field, consumer, status, missingLayers }) => (
          <li key={field} className="rounded-md border border-input px-2 py-1.5 text-xs">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="break-all font-mono font-medium text-foreground">{field}</span>
              <span className="inline-flex items-center gap-1 rounded-full bg-muted px-1.5 py-0.5 font-medium text-foreground">
                <span aria-hidden="true" className={`size-1.5 rounded-full ${statuses[status].indicator}`} />
                {statuses[status].label}
              </span>
              {consumer && <span className="break-all text-muted-foreground">使用方：{consumer}</span>}
            </div>
            {missingLayers.length > 0 && (
              <p className="mt-1 text-muted-foreground">缺失观测层：{missingLayers.map((layer) => layerLabels[layer]).join('、')}</p>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}
