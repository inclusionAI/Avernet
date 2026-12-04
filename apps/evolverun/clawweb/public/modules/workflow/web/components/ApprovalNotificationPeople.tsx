import type { ApprovalNotificationFields } from '../api/approval-notification'

export default function ApprovalNotificationPeople({ notificationIds, notificationNames }: ApprovalNotificationFields) {
  if (!notificationIds?.length) return <span className="text-xs text-muted-foreground">—</span>

  return (
    <ul className="flex min-w-0 flex-wrap gap-1.5">
      {notificationIds.map((id, index) => {
        const name = notificationNames?.[index]?.trim()
        return (
          <li key={`${id}-${index}`} className="max-w-full break-all rounded-full bg-muted px-2.5 py-1 text-xs text-foreground">
            {name && name !== id ? `${name} (${id})` : id}
          </li>
        )
      })}
    </ul>
  )
}
