// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { afterEach, expect, it, vi } from 'vitest'
import GuardianRsiExperimentPaperView from '../GuardianRsiExperimentPaperView'

const api = vi.hoisted(() => ({ get: vi.fn(), exportUrl: () => '/export', getEpisode: vi.fn() }))
vi.mock('../../api/guardian-rsi-experiment', () => ({ guardianRsiExperimentApi: api }))
vi.mock('../../api/guardian-rsi', () => ({ guardianRsiApi: api }))
afterEach(() => { cleanup(); vi.resetAllMocks() })

const metric = { value: 1, confidenceInterval: null }
const comparison = { pairCount: 1, comparablePairCount: 1, effect: 1, confidenceInterval: null }
const pairs = [{ pairKey: 'w|legacy|case', baselineEpisodeId: 'b', candidateEpisodeId: 'c', outcome: 'candidate-win' }]
function response(rows: typeof pairs | undefined) {
  return { experiment: {
    overall: { rescueRate: metric }, cohorts: { baseline: { rescueRate: metric }, candidate: { rescueRate: metric } },
    pairedComparison: { ...comparison, pairs: rows }, references: { artifactRefs: [] }, availability: {},
  } }
}
const detail = (id: string, workflowId: string) => ({ episode: { episodeId: id, workflowId, nodeId: 'n', resolution: 'rescued', failureSignature: `diagnostic-${id}` } })

it.each([false, true])('reads the exact selected settlement in the effective scope (global=%s)', async globalMode => {
  api.get.mockResolvedValue(response(pairs))
  let complete!: (value: ReturnType<typeof detail>) => void
  api.getEpisode.mockImplementationOnce(() => new Promise(resolve => { complete = resolve })).mockResolvedValueOnce(detail('c', 'wf'))
  render(<GuardianRsiExperimentPaperView workflowId="wf" globalMode={globalMode} />)
  fireEvent.click(await screen.findByText('查看 1 组配对证据'))
  const table = screen.getByRole('table', { name: '实验配对明细' })
  expect(within(table).getByText('candidate 胜')).toBeInTheDocument()
  fireEvent.click(within(table).getByRole('button', { name: 'baseline Episode: b' }))
  fireEvent.click(within(table).getByRole('button', { name: 'candidate Episode: c' }))
  const scope = globalMode ? { scope: 'all' } : { workflowId: 'wf' }
  expect(api.getEpisode.mock.calls).toEqual([['b', scope], ['c', scope]])
  expect(await screen.findByText('diagnostic-c')).toBeInTheDocument()
  await act(async () => { complete(detail('b', 'wf')) })
  expect(screen.queryByText('diagnostic-b')).not.toBeInTheDocument()
})

it('removes pair IDs and pending details when switching to a denied workflow', async () => {
  let complete!: (value: ReturnType<typeof detail>) => void
  api.get.mockResolvedValueOnce(response(pairs)).mockRejectedValueOnce(new Error('403 forbidden'))
  api.getEpisode.mockImplementationOnce(() => new Promise(resolve => { complete = resolve }))
  const page = render(<GuardianRsiExperimentPaperView workflowId="wf-A" />)
  fireEvent.click(await screen.findByText('查看 1 组配对证据'))
  fireEvent.click(screen.getByRole('button', { name: 'candidate Episode: c' }))
  page.rerender(<GuardianRsiExperimentPaperView workflowId="wf-B" />)
  expect(screen.queryByText('w|legacy|case')).not.toBeInTheDocument()
  await act(async () => { complete(detail('c', 'wf-A')) })
  expect(await screen.findByText(/403 forbidden/)).toBeInTheDocument()
  expect(screen.queryByText('diagnostic-c')).not.toBeInTheDocument()
})

it('distinguishes an old server from a snapshot with no comparable pairs', async () => {
  api.get.mockResolvedValueOnce(response(undefined)).mockResolvedValueOnce(response([]))
  render(<GuardianRsiExperimentPaperView workflowId="wf" />)
  expect(await screen.findByText('此服务版本未提供逐对证据。')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新查询' }))
  expect(await screen.findByText('当前范围没有可比较的已结算配对。')).toBeInTheDocument()
  expect(api.getEpisode).not.toHaveBeenCalled()
})

it('does not resurrect A evidence when returning from a still-pending B query', async () => {
  let finishB!: (value: ReturnType<typeof response>) => void
  let finishA!: (value: ReturnType<typeof response>) => void
  api.get.mockResolvedValueOnce(response(pairs))
    .mockImplementationOnce(() => new Promise(resolve => { finishB = resolve }))
    .mockImplementationOnce(() => new Promise(resolve => { finishA = resolve }))
  const page = render(<GuardianRsiExperimentPaperView workflowId="A" />)
  expect(await screen.findByText('查看 1 组配对证据')).toBeInTheDocument()
  page.rerender(<GuardianRsiExperimentPaperView workflowId="B" />)
  page.rerender(<GuardianRsiExperimentPaperView workflowId="A" />)
  expect(screen.getByRole('status')).toHaveTextContent('正在加载')
  expect(screen.queryByText('w|legacy|case')).not.toBeInTheDocument()
  await act(async () => { finishB(response(pairs)) })
  expect(screen.queryByText('w|legacy|case')).not.toBeInTheDocument()
  await act(async () => { finishA(response([])) })
  expect(await screen.findByText('当前范围没有可比较的已结算配对。')).toBeInTheDocument()
})
