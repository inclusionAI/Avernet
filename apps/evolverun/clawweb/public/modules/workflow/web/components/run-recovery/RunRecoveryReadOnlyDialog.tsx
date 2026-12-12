import { useId, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { recoveryAccessDenied, recoveryErrorStatus, recoveryRequestBlocked, runRecoveryApi } from '../../api/run-recovery'
import type { RecoveryScope } from '../../types/run-recovery'
import { Button, Modal, ModalContent } from '../callback-compensation/primitives'
import { RecoveryDialogHeader } from './RecoveryDialogHeader'
import { defaultRecoveryForm, recoveryScope, RecoveryScopeForm } from './RecoveryScopeForm'

function previewError(error: unknown, entireRange: boolean) {
  if (recoveryRequestBlocked(error)) return '请求未通过来源校验。请从受信任的工作台地址打开后再操作。'
  if (error && typeof error === 'object' && 'body' in error && typeof error.body === 'string') {
    try {
      const data = JSON.parse(error.body)
      if (typeof data?.code === 'string' && typeof data?.message === 'string' && data.message.trim()) return data.message
    } catch { /* Non-API error responses are not safe display messages. */ }
  }
  if (!entireRange && recoveryErrorStatus(error) === 413) return '匹配的失败运行超过 200 条，请缩小失败完成时间范围后重新预览。'
  return '无法预览失败运行，请检查时间范围后重试。'
}

export function RunRecoveryReadOnlyDialog({ workflowId, title, onClose, onDenied, previewOnlyReason, entireRange = false }: {
  workflowId: string; title?: string; onClose: () => void; onDenied: () => void; previewOnlyReason?: string; entireRange?: boolean
}) {
  const titleId = useId()
  const [form, setForm] = useState(defaultRecoveryForm)
  const [invalidRange, setInvalidRange] = useState(false)
  const preview = useMutation({
    mutationFn: (scope: RecoveryScope) => runRecoveryApi.previewReadOnly(workflowId, scope),
    retry: false, networkMode: 'always', gcTime: 0,
    onError(error) { if (recoveryAccessDenied(error)) onDenied() },
  })

  function makePreview() {
    const scope = recoveryScope(form, true)
    preview.reset()
    setInvalidRange(!scope)
    if (scope) preview.mutate(scope)
  }

  if (recoveryAccessDenied(preview.error)) return null
  const matched = preview.data?.items.length ?? 0
  const alert = preview.isError ? previewError(preview.error, entireRange) : invalidRange
    ? '请选择有效的失败完成时间范围，结束时间必须晚于开始时间，最多 31 天。' : null
  return <Modal open onOpenChange={open => { if (!open) onClose() }}>
    <ModalContent labelledBy={titleId} closeLabel="关闭批量恢复窗口"
      className="flex max-h-[calc(100dvh-2rem)] max-w-[900px] flex-col gap-0 overflow-hidden rounded-xl p-0">
      <RecoveryDialogHeader titleId={titleId} workflowId={workflowId} title={title} step={preview.data ? 'preview' : 'scope'}
        previewOnly previewOnlyReason={previewOnlyReason} />
      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-4 sm:px-6">
        {alert && <p role="alert" className="rounded-lg border border-destructive/20 bg-destructive/5 p-2 text-xs text-destructive">{alert}</p>}
        <p role="status" className="sr-only">{matched > 0 && `数据预览完成，${entireRange ? '首批' : ''}匹配 ${matched} 条失败运行。`}</p>
        <RecoveryScopeForm previewOnly entireRange={entireRange} form={form} preview={preview.data} pending={preview.isPending} onPreview={makePreview}
          onChange={next => { setForm(next); preview.reset(); setInvalidRange(false) }} />
      </div>
      <footer className="flex shrink-0 justify-end border-t border-border bg-card px-4 py-3 sm:px-6">
        <Button size="sm" variant="outline" onClick={onClose}>关闭</Button>
      </footer>
    </ModalContent>
  </Modal>
}
