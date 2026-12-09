const retryClass = 'rounded border border-border px-2 py-0.5 text-primary hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50'

export function notificationReadError(error: unknown): string {
  const status = error && typeof error === 'object' && 'status' in error ? error.status : undefined
  if (status === 403) return '无权查看此运行的通知（403）。收件人身份不授予运行访问权限，请联系运行所有者。'
  if (status === 401) return '登录已失效或尚未登录（401），请通过现有登录入口重新登录。'
  if (status === 404) return '通知不存在或当前账号无权查看（404）。请核对链接和运行访问权限。'
  return '通知记录加载失败，不能推断没有通知或发送成功。请重试。'
}

export default function NotificationReadError({ error, retry, busy }: { error: unknown; retry: () => void; busy: boolean }) {
  return <div role="alert" className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-card px-3 py-2 text-xs">
    <span>{notificationReadError(error)}</span>
    <button type="button" className={retryClass} disabled={busy} onClick={retry}>重试读取通知</button>
  </div>
}
