export type ApprovalRole = 'approver' | 'notifier'
export type PersonalStatus = 'pending' | 'approved' | 'rejected'
export type ApprovalItem = {
  cardId: number; flowId: string; nodeId: string; workflowId: string; workflowTitle: string | null
  message: string | null; approverIds: string[]; status: string; personalStatus: PersonalStatus | null
  matchedApprovers?: Array<{empId: string; personalStatus: PersonalStatus}>
  actionability?: 'available' | 'unknown' | 'none'; createdAt: string; approvalUrl: string
  // Missing permission fields fail closed; NULL recipients or snapshots remain unavailable, not inferred.
  notificationIds?: string[] | null; notificationNames?: string[] | null; approverNames?: string[]
  paramsJson?: string | null; inputJson?: string | null; inputSnapshotAt?: number | null
  taskStatus?: PersonalStatus; canAct?: boolean
}

function statusLabel(status: PersonalStatus | null, actionability?: ApprovalItem['actionability']) {
  return status == null ? '—' : status === 'pending' ? (actionability === 'unknown' ? '待确认' : '待审批') : status === 'approved' ? '已同意' : '已驳回'
}

export function ApprovalItemStatus({item, role}: {item: ApprovalItem; role: ApprovalRole}) {
  if (role === 'notifier') {
    const status = item.taskStatus ?? item.status
    return <>{status === 'pending' ? '任务待审批' : status === 'approved' ? '任务已通过' : status === 'rejected' ? '任务已驳回' : '—'}</>
  }
  return <>{item.matchedApprovers?.length
    ? item.matchedApprovers.map(person => <div key={person.empId}>{person.empId}：{statusLabel(person.personalStatus, item.actionability)}</div>)
    : statusLabel(item.personalStatus, item.actionability)}</>
}

export function ApprovalPeople({ids, names}: {ids?: string[] | null; names?: string[] | null}) {
  if (ids == null) return <span className="text-muted-foreground">历史任务未记录</span>
  if (!ids.length) return <span className="text-muted-foreground">—</span>
  return <div className="space-y-1">{ids.map((id, index) => {
    const name = names?.[index]?.trim()
    return <div key={id} className="break-words">{name && name !== id ? `${name} (${id})` : id}</div>
  })}</div>
}

function readableJson(value: string): string {
  try { return JSON.stringify(JSON.parse(value), null, 2) }
  catch { return value }
}

export function ApprovalInputSnapshot({item}: {item: ApprovalItem}) {
  const snapshotTime = typeof item.inputSnapshotAt === 'number' ? new Date(item.inputSnapshotAt * 1000) : null
  return <details className="min-w-52 max-w-md rounded-md border border-input bg-background text-xs">
    <summary className="cursor-pointer px-3 py-2 text-muted-foreground">审批卡创建时采集的输入快照</summary>
    <div className="space-y-3 border-t border-input p-3">
      <p className="text-muted-foreground">创建审批卡时采集并脱敏保存，不代表原始启动时刻或关联运行的当前输入。</p>
      {snapshotTime && Number.isFinite(snapshotTime.getTime()) && <p className="text-muted-foreground">采集时间：<time dateTime={snapshotTime.toISOString()}>{snapshotTime.toLocaleString()}</time></p>}
      {(['paramsJson', 'inputJson'] as const).map((field, index) => <div key={field}>
        <div className="mb-1 font-medium text-muted-foreground">{index === 0 ? 'params_json' : 'input_json'}</div>
        {item[field] == null
          ? <p className="text-muted-foreground">不可用或无查看权限</p>
          : <pre className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded border border-input bg-card p-2">{readableJson(item[field])}</pre>}
      </div>)}
    </div>
  </details>
}
