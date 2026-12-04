import { inflateRawSync } from 'node:zlib'
import { describe, expect, it } from 'vitest'
import type { ApprovalItem } from '../ApprovalWorkbenchFields'
import { approvalWorkbookRow, createApprovalWorkbook } from '../approval-workbook'

const item: ApprovalItem = {
  cardId: 123, flowId: 'not-exported-run-id', nodeId: 'not-exported-node-id', workflowId: '000701',
  workflowTitle: '发布工作流', message: '确认发布', approverIds: ['00123'], approverNames: [' 张三 '],
  notificationIds: ['00456'], notificationNames: ['李四'], status: 'approved', taskStatus: 'approved',
  personalStatus: 'rejected', createdAt: '2026-11-20T08:12:00Z', approvalUrl: '/approval/not-exported',
  paramsJson: null, inputJson: null,
}

// Read the ZIP local headers and use Node's DEFLATE implementation, not the
// XLSX writer's compression library. Its ZIP entries include their sizes.
async function readZip(blob: Blob): Promise<Map<string, string>> {
  const buffer = await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result as ArrayBuffer)
    reader.onerror = () => reject(reader.error)
    reader.readAsArrayBuffer(blob)
  })
  const bytes = Buffer.from(buffer)
  const signature = 0x04034b50
  expect(bytes.readUInt32LE(0)).toBe(signature)
  const entries = new Map<string, string>()
  for (let offset = 0; bytes.readUInt32LE(offset) === signature;) {
    expect(bytes.readUInt16LE(offset + 6) & 8).toBe(0) // no data descriptor
    const compression = bytes.readUInt16LE(offset + 8)
    const size = bytes.readUInt32LE(offset + 18)
    const nameEnd = offset + 30 + bytes.readUInt16LE(offset + 26)
    const contentStart = nameEnd + bytes.readUInt16LE(offset + 28)
    const name = bytes.toString('utf8', offset + 30, nameEnd)
    const content = bytes.subarray(contentStart, contentStart + size)
    expect([0, 8]).toContain(compression)
    entries.set(name, (compression === 8 ? inflateRawSync(content) : content).toString('utf8'))
    offset = contentStart + size
  }
  return entries
}

function readXml(parts: Map<string, string>, path: string): XMLDocument {
  const text = parts.get(path)
  expect(text).toBeDefined()
  const xml = new DOMParser().parseFromString(text!, 'application/xml')
  expect(xml.querySelector('parsererror')).toBeNull()
  return xml
}

async function readSheet(blob: Blob) {
  const parts = await readZip(blob)
  const book = readXml(parts, 'xl/workbook.xml')
  const sheet = readXml(parts, 'xl/worksheets/sheet1.xml')
  const readText = (entry: Element) => entry.textContent!.replace(
    /_x([0-9a-f]{4})_/gi, (_, hex) => String.fromCharCode(parseInt(hex, 16)),
  )
  const strings = [...readXml(parts, 'xl/sharedStrings.xml').querySelectorAll('si')].map(readText)
  const valueAt = (address: string) => {
    const cell = sheet.querySelector(`c[r="${address}"]`)
    if (!cell) return null
    const index = cell.querySelector('v')?.textContent
    if (index == null && !cell.hasAttribute('t')) return null // Styled blank cell.
    expect(cell.getAttribute('t')).toBe('s')
    expect(index).toMatch(/^\d+$/)
    return strings[Number(index)]
  }
  return {parts, book, sheet, valueAt}
}

const columns = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I']
const headers = [
  '工作流', '工作流 ID', '审批内容', '工作流输入（params_json）', '工作流输入（input_json）',
  '审批人（姓名 / 工号）', '通知人（姓名 / 工号）', '创建时间',
]

describe('approvalWorkbookRow', () => {
  it('projects the displayed values, and omits links, run IDs and unavailable inputs', () => {
    expect(approvalWorkbookRow(item, 'notifier')).toEqual([
      '发布工作流', '000701', '确认发布', null, null, '张三 (00123)', '李四 (00456)',
      new Date(item.createdAt).toLocaleString(), '任务已通过',
    ])
    expect(approvalWorkbookRow(item, 'approver')[8]).toBe('已驳回')
  })

  it('keeps positional person names and matched approver statuses, and only uses supplied snapshots', () => {
    const row = approvalWorkbookRow({
      ...item, workflowTitle: null, message: null, approverIds: ['00123', '00234', '00345', '00456'],
      approverNames: ['张三', '', ' 李四 ', '00456'], notificationIds: null, notificationNames: ['Do not infer'],
      paramsJson: '{"redacted":"***"}', inputJson: 'null',
      matchedApprovers: [
        {empId: '00234', personalStatus: 'pending'}, {empId: '00345', personalStatus: 'approved'},
      ],
      actionability: 'unknown',
    }, 'approver')
    expect(row).toEqual([
      '未知工作流', '000701', '—', '{"redacted":"***"}', 'null', '张三 (00123)\n00234\n李四 (00345)\n00456',
      '—', new Date(item.createdAt).toLocaleString(), '00234：待确认\n00345：已同意',
    ])
    const notifier = approvalWorkbookRow({...item, inputJson: undefined, paramsJson: '[]', taskStatus: undefined}, 'notifier')
    expect(notifier.slice(3, 5)).toEqual(['[]', null])
    expect(notifier[8]).toBe('任务已通过')
  })

  it('honors the exact UTF-16 and line-feed boundaries and marks limits without splitting an emoji', () => {
    const maxUnits = 'a'.repeat(32_765) + '😀'
    const maxLines = 'x\r\n'.repeat(253) + 'last'
    expect(approvalWorkbookRow({...item, paramsJson: maxUnits, inputJson: maxLines}, 'notifier').slice(3, 5))
      .toEqual([maxUnits, 'x\n'.repeat(253) + 'last'])

    const prefix = 'a'.repeat(32_760)
    const [params, input] = approvalWorkbookRow({
      ...item, paramsJson: prefix + '😀' + 'v'.repeat(1_000_000), inputJson: maxLines + '\rhidden',
    }, 'approver').slice(3, 5)
    expect(params).toBe(prefix + '…（已截断）')
    expect(params!.length).toBeLessThanOrEqual(32_767)
    expect(input).toBe('x\n'.repeat(253) + 'last…（已截断）')
    expect(input!.split('\n')).toHaveLength(254)
  })
})

describe('createApprovalWorkbook', () => {
  it('writes a real workbook with exact notifier headers, widths, text IDs and blank snapshot cells', async () => {
    const blob = await createApprovalWorkbook([approvalWorkbookRow(item, 'notifier')], 'notifier')
    expect(blob.type).toBe('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    const {parts, book, sheet, valueAt} = await readSheet(blob)
    expect(book.querySelector('sheet')?.getAttribute('name')).toBe('审批工作台')
    const widths = [...sheet.querySelectorAll('col')].flatMap(col =>
      Array(Number(col.getAttribute('max')) - Number(col.getAttribute('min')) + 1).fill(Number(col.getAttribute('width'))),
    )
    expect(widths).toEqual([26, 24, 44, 48, 48, 28, 28, 27, 24])
    expect(sheet.querySelector('pane')?.getAttribute('ySplit')).toBe('1')
    expect(columns.map(column => valueAt(`${column}1`))).toEqual([...headers, '任务状态'])
    expect(columns.map(column => valueAt(`${column}2`))).toEqual(approvalWorkbookRow(item, 'notifier'))
    expect(sheet.querySelector('hyperlinks')).toBeNull()
    expect([...parts.values()].join('')).not.toContain(item.approvalUrl)
  })

  it('round-trips constructor, toString, __proto__, and other literal text', async () => {
    const values = ['constructor', 'toString', '__proto__', '{"x":"_x000A_"}', '  <&>A\uFFFDB  ']
    const {valueAt} = await readSheet(await createApprovalWorkbook([values], 'approver'))
    expect(columns.slice(0, values.length).map(column => valueAt(`${column}2`))).toEqual(values)
  })

  it('writes formula-looking values as text, escapes XML, and enforces cell limits at serialization', async () => {
    const maxText = '汉'.repeat(32_761) + '…（已截断）'
    const blob = await createApprovalWorkbook([
      ['=1+1', '+00123', '-1', '@SUM(1)', ' \t<&>保留\x00\x0B\x0C\x1F前\uDC00后\uD800\uFFFE\uFFFF ', null, null, null, '😀'],
      ['汉'.repeat(40_000), '字'.repeat(40_000), 'x\r'.repeat(254) + 'lost'],
    ], 'approver')
    const {sheet, valueAt} = await readSheet(blob)
    expect(valueAt('I1')).toBe('个人状态')
    expect(columns.map(column => valueAt(`${column}2`))).toEqual([
      '=1+1', '+00123', '-1', '@SUM(1)', ' \t<&>保留前后 ', null, null, null, '😀',
    ])
    expect(sheet.querySelector('f')).toBeNull()
    expect(valueAt('A3')).toBe(maxText)
    expect(valueAt('B3')).toBe('字'.repeat(32_761) + '…（已截断）')
    expect(valueAt('C3')).toBe('x\n'.repeat(253) + 'x…（已截断）')
  })
})
