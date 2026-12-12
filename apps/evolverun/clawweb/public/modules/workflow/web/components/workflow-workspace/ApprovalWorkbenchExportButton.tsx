import { useEffect, useRef, useState } from 'react'
import { downloadLocalBlob } from '../../utils/download-local-blob'
import { approvalWorkbookRow, createApprovalWorkbook } from './approval-workbook'
import { createApprovalExportReader, searchApprovals } from './approval-workbench-search'
import type { ApprovalRole } from './ApprovalWorkbenchFields'

const MAX_ROWS = 1000
// Bound retained text before constructing the workbook; snapshots can be megabytes per response.
const MAX_TEXT_LENGTH = 4 * 1024 * 1024

async function loadRows(query: string, role: ApprovalRole, signal: AbortSignal) {
  const params = new URLSearchParams(query)
  params.set('limit', '100')
  const rows: ReturnType<typeof approvalWorkbookRow>[] = []
  const cursors = new Set<string>()
  const readBody = createApprovalExportReader()
  let textLength = 0
  while (true) {
    signal.throwIfAborted()
    const {items, nextCursor} = await searchApprovals(params, signal, readBody)
    signal.throwIfAborted()
    if (rows.length + items.length > MAX_ROWS || (nextCursor && rows.length + items.length === MAX_ROWS)) {
      throw new Error(`结果超过 ${MAX_ROWS} 条，请缩小筛选范围后重试`)
    }
    for (const item of items) {
      const row = approvalWorkbookRow(item, role)
      textLength += row.reduce((length, cell) => length + (cell?.length ?? 0), 0)
      if (textLength > MAX_TEXT_LENGTH) throw new Error('结果内容过大，请缩小筛选范围后重试')
      rows.push(row)
    }
    if (nextCursor === null) return rows
    if (!items.length || !nextCursor || cursors.has(nextCursor)) throw new Error('分页结果异常，请重试')
    cursors.add(nextCursor)
    params.set('cursor', nextCursor)
  }
}

export default function ApprovalWorkbenchExportButton({query, role, disabled}: {query: string; role: ApprovalRole; disabled: boolean}) {
  const request = useRef<AbortController | null>(null)
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  async function handleExport() {
    if (disabled || request.current) return
    const controller = new AbortController()
    request.current = controller
    setExporting(true)
    setError(null)
    try {
      const rows = await loadRows(query, role, controller.signal)
      if (!rows.length) throw new Error('当前没有符合条件的已办记录')
      const workbook = await createApprovalWorkbook(rows, role)
      controller.signal.throwIfAborted()
      if (!downloadLocalBlob(workbook, '已办审批.xlsx')) throw new Error('无法下载文件，请重试')
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '请重试')
    } finally {
      request.current = null
      if (!controller.signal.aborted) setExporting(false)
    }
  }

  return <>
    <button type="button" disabled={disabled || exporting} onClick={() => void handleExport()}
      title="导出当前筛选条件下的全部已办记录"
      className="rounded-md border border-input bg-background px-4 py-2 text-sm text-foreground hover:bg-muted disabled:opacity-50">
      {exporting ? '正在导出…' : '导出 Excel'}
    </button>
    {error && <p role="alert" className="basis-full text-sm text-destructive">导出失败：{error}</p>}
  </>
}
