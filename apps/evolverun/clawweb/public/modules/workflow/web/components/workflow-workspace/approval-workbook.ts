import { approvalPersonLabel, approvalStatusDisplay, type ApprovalItem, type ApprovalRole } from './ApprovalWorkbenchFields'

const MAX_CELL_UNITS = 32_767
const MAX_CELL_LINE_FEEDS = 253
const TRUNCATED = '…（已截断）'
const XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

function limitExcelText(value: string | null): string | null {
  if (value === null) return null

  // CRLF can collapse two units into one. There is no need to scan the rest of
  // a large snapshot; XML normalizes CR and CRLF to LF anyway.
  const text = value.slice(0, 2 * (MAX_CELL_UNITS + 1)).replace(/\r\n?/g, '\n')
  let extraLineFeed = -1
  for (let i = 0; i <= MAX_CELL_LINE_FEEDS; i++) {
    extraLineFeed = text.indexOf('\n', extraLineFeed + 1)
    if (extraLineFeed === -1) break
  }

  let result = text
  if (text.length > MAX_CELL_UNITS || extraLineFeed !== -1) {
    let end = Math.min(MAX_CELL_UNITS - TRUNCATED.length, extraLineFeed === -1 ? text.length : extraLineFeed)
    if ((text.codePointAt(end - 1) ?? 0) > 0xffff) end--
    // Copy the short prefix so a projected row doesn't retain a full snapshot
    // through a sliced string while the next page is loaded.
    result = text.slice(0, end).split('').join('') + TRUNCATED
  }
  // Keep XML 1.0 characters only. The Unicode flag preserves valid surrogate pairs.
  return result.replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\uD800-\uDFFF\uFFFE\uFFFF]/gu, '')
}

function approvalPeopleText(ids?: string[] | null, names?: string[] | null): string {
  return ids?.length ? ids.map((id, index) => approvalPersonLabel(id, names?.[index])).join('\n') : '—'
}

export function approvalWorkbookRow(item: ApprovalItem, role: ApprovalRole): Array<string | null> {
  const status = approvalStatusDisplay(item, role)
  return [
    item.workflowTitle || '未知工作流',
    item.workflowId,
    item.message || '—',
    item.paramsJson ?? null,
    item.inputJson ?? null,
    approvalPeopleText(item.approverIds, item.approverNames),
    approvalPeopleText(item.notificationIds, item.notificationNames),
    new Date(item.createdAt).toLocaleString(),
    typeof status === 'string' ? status : status.map(person => person.label).join('\n'),
  ].map(limitExcelText)
}

export async function createApprovalWorkbook(rows: Array<Array<string | null>>, role: ApprovalRole): Promise<Blob> {
  const { default: ExcelJS } = await import('exceljs')
  const workbook = new ExcelJS.Workbook()
  const sheet = workbook.addWorksheet('审批工作台', { views: [{ state: 'frozen', ySplit: 1 }] })
  sheet.columns = [26, 24, 44, 48, 48, 28, 28, 27, 24].map(width => ({
    width,
    style: { numFmt: '@', alignment: { wrapText: true, vertical: 'top' } },
  }))
  sheet.addRow([
    '工作流', '工作流 ID', '审批内容', '工作流输入（params_json）', '工作流输入（input_json）',
    '审批人（姓名 / 工号）', '通知人（姓名 / 工号）', '创建时间', role === 'notifier' ? '任务状态' : '个人状态',
  ]).font = { bold: true }

  for (const row of rows) {
    // A JS string is a text cell, never a formula. Escape the lead underscore
    // of literal SpreadsheetML escapes so Excel doesn't decode them as characters.
    sheet.addRow(row.map(cell => limitExcelText(cell)?.replace(/_(?=x[0-9a-f]{4}_)/gi, '_x005F_') ?? null))
  }
  const bytes = await workbook.xlsx.writeBuffer({ useSharedStrings: true })
  return new Blob([bytes], { type: XLSX_MIME })
}
