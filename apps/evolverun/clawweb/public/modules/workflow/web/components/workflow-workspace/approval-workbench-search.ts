import type { ApprovalItem } from './ApprovalWorkbenchFields'

type SearchBody = {items: ApprovalItem[]; nextCursor: string | null; message?: string; role?: string; scope?: string}
type ReadBody = (response: Response) => Promise<SearchBody>

export async function searchApprovals(params: URLSearchParams, signal: AbortSignal, readBody: ReadBody = response => response.json()) {
  const response = await fetch(`/api/approval/search?${params}`, {signal})
  const body = await readBody(response)
  if (!response.ok) throw new Error(body.message || `查询失败 (${response.status})`)
  if (params.get('role') === 'notifier' && body.role !== 'notifier') throw new Error('当前服务尚不支持通知人查询，请更新服务后重试')
  if (params.get('scope') === 'all' && body.scope !== 'all') throw new Error('当前服务尚不支持管理员全部人员查询')
  return body
}

const EXPORT_PAGE_BYTES = 16 * 1024 * 1024
const EXPORT_TOTAL_BYTES = 64 * 1024 * 1024

/** Cap decoded HTTP body bytes before JSON.parse, not just the retained workbook cells. */
export function createApprovalExportReader(): ReadBody {
  let remaining = EXPORT_TOTAL_BYTES
  return async response => {
    if (!response.body) throw new Error('查询响应为空，请重试')
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    const chunks: string[] = []
    let pageBytes = 0
    try {
      while (true) {
        const {done, value} = await reader.read()
        if (done) break
        pageBytes += value.byteLength
        remaining -= value.byteLength
        if (pageBytes > EXPORT_PAGE_BYTES || remaining < 0) {
          await reader.cancel().catch(() => undefined)
          throw new Error('结果内容过大，请缩小筛选范围后重试')
        }
        chunks.push(decoder.decode(value, {stream: true}))
      }
    } finally {
      reader.releaseLock()
    }
    chunks.push(decoder.decode())
    return JSON.parse(chunks.join('')) as SearchBody
  }
}
