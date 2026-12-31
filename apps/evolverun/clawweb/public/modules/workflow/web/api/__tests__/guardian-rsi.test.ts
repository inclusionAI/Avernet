import { afterEach, describe, expect, it, vi } from 'vitest'
import { guardianRsiApi } from '../guardian-rsi'

const fetchJson = vi.hoisted(() => vi.fn())
vi.mock('@avernet/clawweb-shared/web/api/client', () => ({ fetchJson }))
afterEach(() => vi.resetAllMocks())

describe('Workflow Guardian RSI API', () => {
  it('uses workflow-owned routes for scoped reads', async () => {
    fetchJson.mockResolvedValue({ stats: {} })
    await guardianRsiApi.getStats({ workflowId: 'workflow-1' })
    expect(fetchJson).toHaveBeenLastCalledWith('/api/workflows/workflow-1/guardian-rsi/stats')

    fetchJson.mockResolvedValue({ episodes: [], total: 0, limit: 30, offset: 0 })
    await guardianRsiApi.listEpisodes({ workflowId: 'workflow-1', limit: 30 })
    expect(fetchJson).toHaveBeenLastCalledWith('/api/workflows/workflow-1/guardian-rsi/episodes?limit=30')
  })

  it('requires explicit global scope and keeps it on the workflow API', async () => {
    fetchJson.mockResolvedValue({ stats: {} })
    await guardianRsiApi.getStats({ scope: 'all' })
    expect(fetchJson).toHaveBeenLastCalledWith('/api/workflows/guardian-rsi/stats?scope=all')

    fetchJson.mockResolvedValue({ episodes: [], total: 0, limit: 30, offset: 0 })
    await guardianRsiApi.listEpisodes({ scope: 'all', limit: 30 })
    expect(fetchJson).toHaveBeenLastCalledWith('/api/workflows/guardian-rsi/episodes?scope=all&limit=30')
  })
})
