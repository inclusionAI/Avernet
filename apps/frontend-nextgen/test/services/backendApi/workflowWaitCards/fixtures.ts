/** Shapes returned by the public workflow approval detail and session routes. */
export function approvalResponse(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 12,
    flowId: 'flow-1',
    nodeId: 'review',
    workflowId: 'invoice',
    workflowTitle: '发票审批',
    approvalType: 'HUMAN_CONFIRM',
    message: '确认发票',
    cardFields: [{ label: '金额', value: '100' }],
    approverIds: ['0042', 'reviewer-b'],
    approverNames: ['审核人甲', '审核人乙'],
    approvalPolicy: 'all',
    approvedBy: [],
    rejectedBy: [],
    status: 'pending',
    deliveryMode: 'card-web',
    createdAt: 100,
    resolvedAt: null,
    // Without the old empId query, the route deliberately returns false.
    isApprover: false,
    ...overrides,
  };
}

export function resolutionResponse(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    ok: true,
    action: 'approve',
    status: 'pending',
    approvedBy: ['0042'],
    rejectedBy: [],
    comment: null,
    ...overrides,
  };
}

export function approvalSection(): Record<string, unknown> {
  return {
    id: 'assetSelection',
    title: '资产确认',
    description: '核对推荐资产',
    style: 'warning',
    icon: 'check',
    fields: [
      {
        id: 'authAsset',
        label: '确认确权资产',
        expected: 'recommended.table',
        expectedLabel: 'AI推荐',
        actual: 'current.table',
        actualLabel: '当前',
        actions: [{ key: 'accept', label: '使用推荐', type: 'primary', autoFill: 'recommended.table' }],
        customizable: true,
        placeholder: '自定义内容',
      },
    ],
  };
}
