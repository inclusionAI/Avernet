import { ModalDescription, ModalHeader, ModalTitle } from '../callback-compensation/primitives'

export const recoveryDialogTitle = '批量重跑 / 重试'

const steps = [
  ['scope', '选择范围'],
  ['preview', '数据预览'],
  ['progress', '批次进度'],
  ['result', '最终结果'],
] as const

export function RecoveryDialogHeader({ titleId, workflowId, title, step, previewOnly = false, previewOnlyReason }: {
  titleId: string; workflowId: string; title?: string; step: typeof steps[number][0]; previewOnly?: boolean; previewOnlyReason?: string
}) {
  const current = steps.findIndex(([key]) => key === step)
  const reason = typeof previewOnlyReason === 'string' ? previewOnlyReason.trim() : ''
  return <ModalHeader className="shrink-0 space-y-2 border-b border-border px-4 pt-5 sm:px-6">
    <div className="flex items-center gap-2 pr-8">
      <RecoveryIcon className="size-5 shrink-0 text-primary" />
      <ModalTitle id={titleId} className="text-lg font-semibold">
        {recoveryDialogTitle}{previewOnly && <span className="sr-only">（只读预览）</span>}
      </ModalTitle>
    </div>
    <ModalDescription className="break-words text-xs text-muted-foreground">
      仅{previewOnly ? '预览' : '处理'}当前工作流的失败运行 · {title || workflowId}
      {title && title !== workflowId ? <> · <code className="break-all">{workflowId}</code></> : null}
      {previewOnly && <>
        <span className="mt-2 block">暂不可执行：{reason || '当前仅支持只读预览。'}</span>
        <span className="block">不会创建批次或向 Bot 发送请求。</span>
      </>}
    </ModalDescription>
    <ol aria-label="批量操作步骤" className="grid grid-cols-4 gap-2">
      {steps.map(([key, label], index) => {
        const active = step === key
        const unavailable = previewOnly && (key === 'progress' || key === 'result')
        return <li key={key} aria-current={active ? 'step' : undefined}
          className={`flex flex-wrap content-start items-center gap-1 border-t-2 py-2 text-xs ${current >= index ? 'border-primary text-primary' : 'border-border text-muted-foreground'}`}>
          <span aria-hidden="true" className={`grid size-5 shrink-0 place-items-center rounded-full ${active ? 'bg-primary text-primary-foreground' : 'bg-muted'}`}>{index + 1}</span>
          <span>{label}</span>
          {unavailable && <span className="basis-full text-[11px]">暂不可用</span>}
        </li>
      })}
    </ol>
  </ModalHeader>
}

export function RecoveryIcon({ className }: { className: string }) {
  return <svg className={className} aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="m3 7 9-4 9 4-9 4-9-4Zm0 5 9 4 9-4M3 17l9 4 9-4" />
  </svg>
}
