import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import type { CompressionObservation } from '../../api/hooks'
import {
  CompressionBenefitStrip,
  CompressionEvidenceChain,
  CompressionEvidenceIntegrity,
  CompressionEvidenceRates,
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

  it('keeps missing net benefit values explicit instead of displaying zero', () => {
    render(<CompressionBenefitStrip inputTokens={1500} outputTokens={1200} />)

    const region = screen.getByRole('region', { name: '压缩收益' })
    expect(region).toHaveTextContent('1,500 tokens')
    expect(region).toHaveTextContent('1,200 tokens')
    expect(region).toHaveTextContent('net saved')
    expect(region).toHaveTextContent('当前部署尚未上报')
  })


  it('renders explicit evidence rates and raw saved separately from net saved', () => {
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

    expect(screen.getByRole('region', { name: '压缩收益' })).toHaveTextContent('450 tokens')
    expect(screen.getByRole('region', { name: '压缩收益' })).toHaveTextContent('320 tokens')
    expect(screen.getByRole('region', { name: '压缩证据率' })).toHaveTextContent('受保护回执率')
    expect(screen.getByRole('region', { name: '压缩证据率' })).toHaveTextContent('0.0%')
  })

  it('distinguishes evidence digest mismatch and preserves the write/effect boundary', () => {
    const events: CompressionObservation[] = [{
      eventId: 'event-1',
      sidecarWritten: true,
      effectiveInPrompt: false,
      evidence: [{
        field: 'sessionSidecar',
        consumer: 'host',
        status: 'mismatch',
        layerDigests: { structured: 'a', prompt: 'b', finalRequest: 'c' },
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
})
