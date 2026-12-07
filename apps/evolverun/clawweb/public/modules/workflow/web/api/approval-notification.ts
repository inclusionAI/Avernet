import type { ApprovalCardSummary } from '@avernet/clawweb-shared/web/api/client'

export type ApprovalNotificationFields = {
  /** Targets recorded at card creation, not a delivery receipt. Omitted when unavailable; null when unrecorded. */
  notificationIds?: string[] | null
  notificationNames?: string[] | null
}

export type ApprovalCardWithNotifications = ApprovalCardSummary & ApprovalNotificationFields
