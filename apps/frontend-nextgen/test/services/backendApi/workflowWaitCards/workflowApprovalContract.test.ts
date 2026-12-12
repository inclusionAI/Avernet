import { backendRequest } from '@/services/backendApi/httpClient';
import { getWorkflowApproval } from '@/services/backendApi/workflowWaitCards';
import { approvalResponse, approvalSection } from './fixtures';

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));
const request = jest.mocked(backendRequest);
beforeEach(() => request.mockReset());

it('returns complete details and derives display aliases only from validated formal fields', async () => {
  const section = approvalSection();
  const detail = { assetSelection: { authAsset: { action: 'accept', value: 'recommended.table' } } };
  const response = approvalResponse({
    sections: [section],
    display: { title: '资产复核', confirmLabel: '确认资产', footer: '' },
    approvedBy: ['0042'],
    rejectedBy: ['reviewer-b'],
    status: 'rejected',
    resolvedAt: 200,
    comment: JSON.stringify({ note: '已复核', detail }),
    note: '已复核',
    detail,
    // Unrecognized fields must never shadow the derived values.
    title: 'untrusted',
    fields: [],
    approvers: [],
    policy: 'any',
    opinions: [],
    empId: 'forged',
  });
  request.mockResolvedValue(response);
  const result = await getWorkflowApproval(12);
  expect(result).toMatchObject({
    id: 12,
    flowId: 'flow-1',
    nodeId: 'review',
    workflowId: 'invoice',
    workflowTitle: '发票审批',
    approvalType: 'HUMAN_CONFIRM',
    status: 'rejected',
    message: '确认发票',
    title: '资产复核',
    fields: [{ label: '金额', value: '100' }],
    cardFields: [{ label: '金额', value: '100' }],
    sections: [section],
    policy: 'all',
    approvalPolicy: 'all',
    approvers: [
      { id: '0042', name: '审核人甲' },
      { id: 'reviewer-b', name: '审核人乙' },
    ],
    opinions: [
      { userId: '0042', action: 'approve' },
      { userId: 'reviewer-b', action: 'reject' },
    ],
    createdAt: 100,
    resolvedAt: 200,
    deliveryMode: 'card-web',
    comment: response.comment,
    note: '已复核',
    detail,
  });
  expect(result).not.toHaveProperty('empId');
  expect(result.opinions.every((opinion) => !('comment' in opinion))).toBe(true);
});

it.each(['any', 'all', 'majority'])('accepts the repository policy %s', async (approvalPolicy) => {
  request.mockResolvedValue(approvalResponse({ approvalPolicy }));
  await expect(getWorkflowApproval(12)).resolves.toHaveProperty('policy', approvalPolicy);
});

it('preserves legacy empty fields, nullable metadata, and absent optional content', async () => {
  request.mockResolvedValue(
    approvalResponse({
      workflowTitle: null,
      approvalType: null,
      message: null,
      cardFields: [],
      approverNames: [],
    }),
  );
  const result = await getWorkflowApproval(12);
  expect(result).toMatchObject({
    title: '审批请求',
    workflowTitle: null,
    approvalType: null,
    message: null,
    fields: [],
    opinions: [],
  });
  expect(result.approvers[0]).toEqual({ id: '0042', name: '0042' });
  expect(result.sections).toBeUndefined();
  expect(result.display).toBeUndefined();
});

it.each([
  [{ message: '正文', workflowTitle: '流程' }, '正文'],
  [{ message: '', workflowTitle: '流程' }, '流程'],
  [{ message: '正文', display: { title: '' } }, ''],
])('uses the public page title precedence %p', async (overrides, title) => {
  request.mockResolvedValue(approvalResponse(overrides));
  await expect(getWorkflowApproval(12)).resolves.toHaveProperty('title', title);
});

it('supports the route-tested items section shape while exposing uniform fields', async () => {
  const { fields, ...section } = approvalSection();
  request.mockResolvedValue(approvalResponse({ sections: [{ ...section, items: fields }] }));
  const result = await getWorkflowApproval(12);
  expect(result.sections?.[0].fields).toEqual(fields);
  expect(result.sections?.[0].items).toEqual(fields);
});

it('drops unknown display keys without allowing executable content to leak into the view model', async () => {
  request.mockResolvedValue(approvalResponse({ display: { title: '标题', html: '<script>ignored</script>' } }));
  await expect(getWorkflowApproval(12)).resolves.toHaveProperty('display', { title: '标题' });
});

it.each([
  null,
  [],
  'login',
  '<html>login</html>',
  { data: approvalResponse() },
  { ok: true },
  { actionType: 'LOGIN' },
  { buserviceErrorCode: 'USER_NOT_LOGIN' },
])('rejects non-contract detail responses %p', async (response) => {
  request.mockResolvedValue(response);
  await expect(getWorkflowApproval(12)).rejects.toThrow();
});

it.each([
  ['id', '12'],
  ['id', 12.5],
  ['id', 0],
  ['flowId', ''],
  ['flowId', '   '],
  ['flowId', 1],
  ['nodeId', null],
  ['workflowId', null],
  ['workflowTitle', {}],
  ['approvalType', 1],
  ['message', {}],
  ['cardFields', {}],
  ['cardFields', [{ label: '金额', value: 100 }]],
  ['cardFields', [{ label: null, value: '' }]],
  ['approverIds', '0042'],
  ['approverIds', [42]],
  ['approverIds', ['']],
  ['approverNames', [null]],
  ['approvalPolicy', 'unknown'],
  ['status', 'waiting'],
  ['status', 'expired'],
  ['status', 'cancelled'],
  ['approvedBy', null],
  ['rejectedBy', [1]],
  ['deliveryMode', ''],
  ['createdAt', '100'],
  ['createdAt', -1],
  ['resolvedAt', '200'],
  ['isApprover', 'false'],
  ['sections', {}],
  ['sections', [null]],
  ['display', []],
  ['display', { title: 1 }],
  ['display', { title: 'x'.repeat(1001) }],
  ['comment', {}],
  ['note', []],
  ['detail', []],
  ['detail', { value: NaN }],
])('rejects malformed formal field %s', async (key, value) => {
  request.mockResolvedValue(approvalResponse({ [key]: value }));
  await expect(getWorkflowApproval(12)).rejects.toThrow();
});

it.each([
  'id',
  'flowId',
  'nodeId',
  'workflowId',
  'workflowTitle',
  'approvalType',
  'message',
  'cardFields',
  'approverIds',
  'approverNames',
  'approvalPolicy',
  'approvedBy',
  'rejectedBy',
  'status',
  'deliveryMode',
  'createdAt',
  'resolvedAt',
  'isApprover',
])('does not default missing required wire field %s into plausible approval data', async (key) => {
  const response = approvalResponse();
  delete response[key];
  request.mockResolvedValue(response);
  await expect(getWorkflowApproval(12)).rejects.toThrow();
});

it.each([
  { id: 'x', title: 'x' },
  { ...approvalSection(), fields: 'text' },
  { ...approvalSection(), style: 'unrecognized' },
  { ...approvalSection(), fields: [{ id: 'x', label: 'x', customizable: 'true' }] },
  {
    ...approvalSection(),
    fields: [{ id: 'x', label: 'x', actions: [{ key: 'accept', label: 'x', type: 'execute' }] }],
  },
  {
    ...approvalSection(),
    fields: [
      { id: 'x', label: 'x' },
      { id: 'x', label: 'duplicate' },
    ],
  },
])('fails closed on malformed interactive sections %p', async (section) => {
  request.mockResolvedValue(approvalResponse({ sections: [section] }));
  await expect(getWorkflowApproval(12)).rejects.toThrow();
});

it('rejects duplicate section ids instead of creating an ambiguous decision detail binding', async () => {
  request.mockResolvedValue(approvalResponse({ sections: [approvalSection(), approvalSection()] }));
  await expect(getWorkflowApproval(12)).rejects.toThrow();
});
