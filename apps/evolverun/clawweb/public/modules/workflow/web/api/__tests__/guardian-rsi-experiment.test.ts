import { afterEach, describe, expect, it, vi } from 'vitest'
import { guardianRsiExperimentApi } from '../guardian-rsi-experiment'

const fetchJson = vi.hoisted(() => vi.fn())
vi.mock('@avernet/clawweb-shared/web/api/client', () => ({ fetchJson }))
afterEach(() => vi.resetAllMocks())

describe('Guardian RSI Experiment View API', () => {
  it('uses the workflow-scoped read-only route and time range', async () => {
    fetchJson.mockResolvedValue({ experiment: {} })
    await guardianRsiExperimentApi.get({ workflowId: 'wf-1', fromMs: 10, toMs: 20 })
    expect(fetchJson).toHaveBeenLastCalledWith('/api/workflows/wf-1/guardian-rsi/experiments?fromMs=10&toMs=20')
  })

  it('keeps explicit global scope on the global route', async () => {
    fetchJson.mockResolvedValue({ experiment: {} })
    await guardianRsiExperimentApi.get({ scope: 'all' })
    expect(fetchJson).toHaveBeenLastCalledWith('/api/workflows/guardian-rsi/experiments?scope=all')
  })
})
