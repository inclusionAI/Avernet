type Cell = string | number | null | undefined
export type ExportRows = (headers: string[], rows: Cell[][]) => void

function quote(value: Cell) {
  const text = String(value ?? '')
  // Quoting alone doesn't prevent spreadsheet formula evaluation. Keep signed numbers numeric.
  const unsafe = typeof value === 'string' && /^(?:[\t\r\n]|[\s\p{Cc}\p{Cf}]*[=+@\-＝＋＠－])/u.test(text)
  return `"${unsafe ? "'" : ''}${text.replaceAll('"', '""')}"`
}

export function exportPage(runId: string, title: string, headers: string[], rows: Cell[][]) {
  const records = [['run_id', ...headers], ...rows.map(row => [runId, ...row])]
  const csv = records.map(row => row.map(quote).join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF', csv], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `压缩实验-${title}.csv`
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
