import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import type { CompressionObservation } from '../../api/hooks'
import {
  CompressionArmComparison,
  CompressionBenefitStrip,
  CompressionEvidenceChain,
  CompressionEvidenceIntegrity,
  CompressionEvidenceRates,
  CompressionExperimentBenefit,
  CompressionStepTimeline,
} from '../CompressionEvidenceViews'

afterEach(() => cleanup())

describe('CompressionEvidenceViews', () => {
  it('renders the step pipeline without raw prompt or tool output content', () => {
    const rawPrompt = 'RAW_PROMPT_SHOULD_NOT_RENDER'
    const rawToolOutput = 'RAW_TOOL_OUTPUT_SHOULD_NOT_RENDER'
    const event: CompressionObservation & Record<string, unknown> = {
      eventId: 'event-1',
      phase: 'structured-context',
      prompt: rawPrompt,
      toolOutput: rawToolOutput,
      steps: [{
        stepId: 'dedup-1',
        technique: 'dedup',
        inputTokens: 1200,
        outputTokens: 700,
        durationMs: 4,
        triggeredRules: ['configured'],
      }],
    }

    render(<CompressionStepTimeline events={[event]} />)

    expect(screen.getByRole('region', { name: '压缩步骤流水线' })).toBeInTheDocument()
    expect(screen.getByText('结构去重')).toBeInTheDocument()
    expect(screen.getByText('configured')).toBeInTheDocument()
    expect(screen.queryByText(rawPrompt)).not.toBeInTheDocument()
    expect(screen.queryByText(rawToolOutput)).not.toBeInTheDocument()
  })

  it('keeps missing raw and net savings explicit even with legacy savings', () => {
    render(<CompressionBenefitStrip inputTokens={1500} outputTokens={1200} savedTokens={300} />)

    const region = screen.getByRole('region', { name: '压缩收益' })
    expect(region).toHaveTextContent('1,500 tokens')
    expect(region).toHaveTextContent('1,200 tokens')
    expect(within(region).getByText('raw saved').parentElement).toHaveTextContent('raw saved—')
    expect(within(region).getByText('net saved').parentElement).toHaveTextContent('net saved—')
    expect(within(region).getByText('旧口径节省').parentElement).toHaveTextContent('300 tokens')
    expect(region).toHaveTextContent('当前部署尚未上报')
  })


  it('renders explicit evidence rates and keeps legacy, raw and net savings separate', () => {
    render(
      <>
        <CompressionBenefitStrip
          inputTokens={1000}
          outputTokens={600}
          savedTokens={400}
          rawSavedTokens={450}
          netSavedTokens={320}
        />
        <CompressionEvidenceRates
          sidecarWriteRate={1}
          hostRestoreRate={0.5}
          effectivePromptRate={0.25}
          protectedReceiptRate={1}
          egressCollisionRate={0}
        />
      </>,
    )

    const benefit = within(screen.getByRole('region', { name: '压缩收益' }))
    expect(benefit.getByText('旧口径节省').parentElement).toHaveTextContent('400 tokens')
    expect(benefit.getByText('raw saved').parentElement).toHaveTextContent('450 tokens')
    expect(benefit.getByText('net saved').parentElement).toHaveTextContent('320 tokens')
    expect(screen.getByRole('region', { name: '压缩证据率' })).toHaveTextContent('受保护回执率')
    expect(screen.getByRole('region', { name: '压缩证据率' })).toHaveTextContent('0.0%')
  })

  it('totals offline raw savings only when every case reports that metric', () => {
    const legacy = {
      caseId: 'legacy', inputTokens: 100, outputTokens: 80, savedTokens: 20,
      compressionRatio: 0.8, durationMs: 5,
    }
    const explicit = { ...legacy, caseId: 'explicit', rawSavedTokens: 7 }
    const { rerender } = render(<CompressionExperimentBenefit cases={[explicit, legacy]} />)
    const region = within(screen.getByRole('region', { name: '实验净收益瀑布' }))
    expect(region.getByText('raw saved').parentElement).toHaveTextContent('raw saved—')

    rerender(<CompressionExperimentBenefit cases={[explicit, { ...legacy, rawSavedTokens: 0 }]} />)
    expect(region.getByText('raw saved').parentElement).toHaveTextContent('raw saved7')
  })

  it('shows explicit arm savings without replacing missing, zero or negative values', () => {
    render(<CompressionArmComparison arms={[
      { arm: 'baseline', eventCount: 1, inputTokens: 100, outputTokens: 80,
        savedTokens: 20, rawSavedTokens: null, netSavedTokens: null, effectiveCount: null, fallbackCount: 0 },
      { arm: 'experiment', eventCount: 2, inputTokens: 80, outputTokens: 80,
        savedTokens: 0, rawSavedTokens: 0, netSavedTokens: -7, effectiveCount: 0, fallbackCount: null },
    ]} />)

    const table = within(screen.getByRole('table', { name: '上下文压缩 baseline 与 experiment 对照' }))
    const [header, baseline, experiment] = table.getAllByRole('row')
    expect(within(header).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual([
      '分组', '事件数', '输入', '输出', '旧口径节省', 'raw saved', 'net saved', '生效', 'fallback',
    ])
    expect(within(baseline).getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
      '1', '100', '80', '20', '—', '—', '—', '0',
    ])
    expect(within(experiment).getAllByRole('cell').map((cell) => cell.textContent)).toEqual([
      '2', '80', '80', '0', '0', '-7', '0', '—',
    ])
  })

  it('distinguishes sanitized field mismatch and preserves the write/effect boundary', () => {
    const events: CompressionObservation[] = [{
      eventId: 'event-1',
      sidecarWritten: true,
      effectiveInPrompt: false,
      evidenceFields: [{
        field: 'sessionSidecar',
        consumer: 'host',
        status: 'mismatch',
        missingLayers: [],
      }],
    }]

    render(
      <>
        <CompressionEvidenceChain events={events} />
        <CompressionEvidenceIntegrity events={events} />
      </>,
    )

    expect(screen.getByText('sidecar 写入')).toBeInTheDocument()
    expect(screen.getByText('已确认')).toBeInTheDocument()
    expect(screen.getByText('进入 prompt')).toBeInTheDocument()
    expect(screen.getAllByText('未确认')).toHaveLength(2)
    expect(screen.getByText('不一致')).toBeInTheDocument()
    expect(screen.getByText('sessionSidecar')).toBeInTheDocument()
  })

  it('does not fall back to raw evidence when there are no sanitized fields', () => {
    const legacyObservation = {
      eventId: 'legacy',
      evidence: [{ field: 'rawField', status: 'match', layerDigests: { structured: 'rawDigest' } }],
    }

    const { container } = render(<CompressionEvidenceIntegrity events={[legacyObservation]} />)

    expect(container).toBeEmptyDOMElement()
  })
})
