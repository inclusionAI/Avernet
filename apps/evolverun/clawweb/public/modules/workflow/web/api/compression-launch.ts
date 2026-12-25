export const compressionAlgorithms = ['full', 'recency', 'priority', 'summary', 'random', 'typed', 'typed-compact'] as const
export type CompressionAlgorithm = typeof compressionAlgorithms[number]
export type CompressionConfig = {
  name: string
  cases: number
  seed: number
  budgetPercent: number
  algorithms: CompressionAlgorithm[]
}
export type CompressionExecutor = { available: boolean; executor: string | null }

function nonBlank(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0
}

// Keep the HTTP status: only a 202 receipt confirms submission, not a 200 from an older host.
async function request(endpoint: 'executor' | 'runs', init: RequestInit): Promise<Record<string, unknown>> {
  let response: Response
  try {
    response = await fetch(`/api/bench/compression/${endpoint}`, { ...init, credentials: 'include' })
  } catch {
    throw new Error(init.signal?.aborted ? '请求超时，请重试。' : '无法连接 ClawWeb，请检查网络后重试。')
  }
  const body: unknown = await response.json().catch(() => null)
  const data = body && typeof body === 'object' && !Array.isArray(body) ? body as Record<string, unknown> : {}
  if (response.status === 404 || response.status === 405 || (response.ok && !body && endpoint === 'executor')) {
    throw new Error('当前环境未提供实验提交接口，可能是旧版 ClawWeb。请升级后刷新状态。')
  }
  if (response.status !== (endpoint === 'runs' ? 202 : 200)) {
    throw new Error(nonBlank(data.message) ? data.message : `接口响应异常（HTTP ${response.status}）。`)
  }
  return data
}

export async function readCompressionExecutor(signal: AbortSignal): Promise<CompressionExecutor> {
  const { available, executor } = await request('executor', {
    method: 'GET', cache: 'no-store', signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
  })
  if (available === false && executor === null) return { available: false, executor: null }
  if (typeof available !== 'boolean' || !nonBlank(executor)) {
    throw new Error('无法确认 Worker 状态或运行位置，请刷新状态。')
  }
  return { available, executor: available ? executor : null }
}

export async function createCompressionRun(input: CompressionConfig & { requestId: string }) {
  const { runId, status } = await request('runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-ClawWeb-Compression': 'v1' },
    body: JSON.stringify(input),
    signal: AbortSignal.timeout(30_000),
  })
  if (!nonBlank(runId) || !nonBlank(status)) throw new Error('未收到有效的实验编号和状态，无法确认提交结果。')
  return { runId, status }
}
