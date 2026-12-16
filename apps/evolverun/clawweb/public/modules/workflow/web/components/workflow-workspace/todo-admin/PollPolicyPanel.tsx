import { useEffect, useState } from 'react'
import type { TodoPollPolicy } from '../../../../shared/approval-todo-admin.js'
import { todoAdmin } from '../../../api/approval-todo-admin'
import { button } from './presentation'

function configHref(value: unknown): string | null {
  if (typeof value !== 'string') return null
  try {
    const url = new URL(value)
    // The host sends a canonical URL. Don't repair malformed or legacy links.
    return (url.protocol === 'https:' || url.protocol === 'http:') && value === `${url.origin}/app-config` ? value : null
  } catch { return null }
}

export default function PollPolicyPanel() {
  const [read, setRead] = useState<TodoPollPolicy | 'loading' | 'error'>('loading')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const request = new AbortController()
    todoAdmin.pollPolicy(request.signal).then(
      policy => { if (!request.signal.aborted) setRead(policy) },
      () => { if (!request.signal.aborted) setRead('error') },
    )
    return () => request.abort()
  }, [attempt])

  const refresh = () => { setRead('loading'); setAttempt(n => n + 1) }
  const href = typeof read === 'object' ? configHref(read.configUrl) : null
  return <section aria-labelledby="todo-poll-policy-title" className="space-y-3 p-4 text-sm">
    <h2 id="todo-poll-policy-title" className="font-semibold">审批结果查询方式</h2>
    <p className="text-muted-foreground">这里只显示全局已保存的设置。各服务实例分别刷新配置，不代表所有实例都已生效。</p>
    {read === 'loading' ? <p role="status">正在读取全局配置…</p>
      : read === 'error' ? <p role="alert" className="text-destructive">状态未知：未能读取全局配置。</p>
      : <p role="status"><strong>{read.enabled ? '全局已保存：开启' : '全局已保存：关闭'}</strong><span className="ml-2">{read.enabled ? '使用审批待办清单查询审批结果。' : '使用原查询读取审批结果。'}</span></p>}
    <div className="flex flex-wrap items-center gap-3">
      <button type="button" className={button} onClick={refresh} disabled={read === 'loading'}>{read === 'error' ? '重试' : '刷新状态'}</button>
      {href && <a className="inline-block text-primary underline underline-offset-2" href={href} target="_blank" rel="noopener noreferrer">查看应用配置<span className="sr-only">（在新标签页中打开）</span></a>}
    </div>
  </section>
}
