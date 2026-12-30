import { useId, useState } from 'react'
import type { CompressionStepObservation } from '../../shared/compression-step-observation'

const VISIBLE_STEPS = 5
const numberFormat = new Intl.NumberFormat('zh-CN')
const format = (value?: number) => value == null ? '—' : numberFormat.format(value)

export function CompressionSteps({ steps }: { steps: CompressionStepObservation[] }) {
  const [expanded, setExpanded] = useState(false)
  const listId = useId()
  const visibleSteps = expanded ? steps : steps.slice(0, VISIBLE_STEPS)
  return (
    <section className="mt-3 rounded-xl border border-input bg-muted/50 p-3" aria-label="压缩步骤明细">
      <h5 className="mb-2 text-xs font-semibold text-foreground">压缩步骤 · {steps.length} 步</h5>
      <ol id={listId} className="space-y-2 border-l border-input pl-3">
        {visibleSteps.map((step, index) => {
          const input = step.inputTokens
          const output = step.outputTokens
          const ratio = input != null && input > 0 && output != null ? Math.min(100, output / input * 100) : null
          return (
            <li key={`${index}-${step.stepId ?? ''}`} className="text-xs">
              <p className="flex flex-wrap items-baseline gap-x-2 font-medium text-foreground">
                <span>#{index + 1} {step.technique ?? '未标注技术'}</span>
                {step.stepId && <span className="font-mono text-muted-foreground">{step.stepId}</span>}
              </p>
              {ratio != null && (
                <div className="mt-1 h-1 overflow-hidden rounded bg-secondary" aria-hidden="true">
                  <div className="h-full rounded bg-primary" style={{ width: `${ratio}%` }} />
                </div>
              )}
              <p className="mt-1 text-muted-foreground">
                {input != null || output != null ? `${format(input)} → ${format(output)} tokens` : 'token 数未上报'}
                {step.durationMs != null && ` · ${format(step.durationMs)} ms`}
              </p>
              {!!step.triggeredRules?.length && (
                <p className="mt-1 break-words text-muted-foreground">触发规则：{step.triggeredRules.join('、')}</p>
              )}
            </li>
          )
        })}
      </ol>
      {steps.length > VISIBLE_STEPS && (
        <button type="button" aria-expanded={expanded} aria-controls={listId} onClick={() => setExpanded(!expanded)}
          className="mt-2 rounded px-2 py-1 text-xs font-medium text-primary hover:bg-secondary">
          {expanded ? '收起步骤' : `显示其余 ${steps.length - VISIBLE_STEPS} 步`}
        </button>
      )}
    </section>
  )
}
