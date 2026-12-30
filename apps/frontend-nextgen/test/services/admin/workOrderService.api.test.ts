/** @jest-environment node */
import { getCapabilities } from '@/capabilities';
import { workOrderService } from '@/services/admin/workOrderService';
import * as notificationController from '@/services/backendApi/admin/notificationController';
import * as workOrderController from '@/services/backendApi/admin/workOrderController';
import { identityService } from '@/services/workspace/identityService';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

jest.mock('@/services/backendApi/admin/workOrderController');
jest.mock('@/services/backendApi/admin/notificationController');
// ensureUserId 数据源 = getCapabilities().getHumanIdentity()；auto-mock 出可控能力访问器（避免在 hoisted factory 内引用 jest）。
// capability 未就绪时 ensureUserId 仍走 identityService.loadIdentities 兜底（默认失败降级为 error）。
jest.mock('@/capabilities');
jest.mock('@/services/workspace/identityService');
jest.mock('@tc-chat/adapters', () => ({}));

const wc = workOrderController as unknown as Record<string, jest.Mock<any>>;
const getCapabilitiesMock = getCapabilities as unknown as jest.Mock;
// notificationController 被 mock 以隔离 markNotificationRead（本文件不测它）。
void (notificationController as unknown as Record<string, jest.Mock<any>>);

/** 固定能力：恒返回给定操作者身份（null = 未就绪）。默认 userId-only（不落 user_name）。 */
function setUserIdentity(value: { userId: string; displayName?: string | null } | null): void {
  const capVal = value ? { userId: value.userId, displayName: value.displayName ?? null } : null;
  getCapabilitiesMock.mockReturnValue({
    getHumanIdentity: () => ({ status: 'available', value: capVal }),
  });
}

beforeEach(() => {
  jest.resetAllMocks();
  // 命中缓存用例取能力 user_id='900003'；未就绪用例（setUserIdentity(null)）走 ensureUserId 补拉，默认失败降级为 error（不发业务请求）。
  (identityService.loadIdentities as unknown as jest.Mock<any>).mockResolvedValue({
    ok: false,
    error: { code: 'IDENTITY_LOAD_FAILED', friendlyMessage: '', canRetry: true },
  });
  setUserIdentity({ userId: '900003', displayName: null });
});

describe('workOrderService.list 参数对齐 clawweb=Avernet', () => {
  it('initiated_mine + NOTIFICATION → INITIATED_BY_ME + NOTICE，page→page_no，注入 user_id', async () => {
    wc.listWorkOrders.mockResolvedValue({ success: true, data: { items: [], total: 0 } });
    await workOrderService.list({ view: 'initiated_mine', category: 'NOTIFICATION', page: 2, pageSize: 10 });
    expect(wc.listWorkOrders).toHaveBeenCalledWith({
      user_id: '900003',
      page_no: 2,
      page_size: 10,
      query_type: 'INITIATED_BY_ME',
      item_type: 'NOTICE',
    });
  });

  it('pending_mine + APPROVAL → PENDING_FOR_ME + APPROVAL；默认 page_no=1/page_size=20', async () => {
    wc.listWorkOrders.mockResolvedValue({ success: true, data: { items: [], total: 0 } });
    await workOrderService.list({ view: 'pending_mine', category: 'APPROVAL' });
    expect(wc.listWorkOrders).toHaveBeenCalledWith(
      expect.objectContaining({
        query_type: 'PENDING_FOR_ME',
        item_type: 'APPROVAL',
        page_no: 1,
        page_size: 20,
        user_id: '900003',
      }),
    );
  });

  it('ALL 分类 → item_type=ALL', async () => {
    wc.listWorkOrders.mockResolvedValue({ success: true, data: { items: [], total: 0 } });
    await workOrderService.list({ view: 'processed', category: 'ALL' });
    expect(wc.listWorkOrders).toHaveBeenCalledWith(
      expect.objectContaining({ query_type: 'PROCESSED_BY_ME', item_type: 'ALL' }),
    );
  });

  it('能力未就绪时返回 error 不发请求', async () => {
    setUserIdentity(null);
    const r = await workOrderService.list({ view: 'pending_mine', category: 'ALL' });
    expect(r.error).toBeDefined();
    expect(wc.listWorkOrders).not.toHaveBeenCalled();
  });
});

describe('workOrderService.approve / reject → 统一审批入口', () => {
  it('approve 未给 remark → decision=APPROVED, review_remark=null + user_id', async () => {
    wc.submitWorkOrderApproval.mockResolvedValue({ success: true, data: {} });
    await workOrderService.approve(30001);
    expect(wc.submitWorkOrderApproval).toHaveBeenCalledWith(
      30001,
      { decision: 'APPROVED', review_remark: null },
      { user_id: '900003' },
    );
  });

  it('approve 给 remark → decision=APPROVED, review_remark=trim 后值', async () => {
    wc.submitWorkOrderApproval.mockResolvedValue({ success: true, data: {} });
    await workOrderService.approve(30001, ' 同意 ');
    expect(wc.submitWorkOrderApproval).toHaveBeenCalledWith(
      30001,
      { decision: 'APPROVED', review_remark: '同意' },
      { user_id: '900003' },
    );
  });

  it('reject 传 review_remark（必填）→ decision=REJECTED + user_id', async () => {
    wc.submitWorkOrderApproval.mockResolvedValue({ success: true, data: {} });
    await workOrderService.reject(30001, '理由不充分');
    expect(wc.submitWorkOrderApproval).toHaveBeenCalledWith(
      30001,
      { decision: 'REJECTED', review_remark: '理由不充分' },
      { user_id: '900003' },
    );
  });

  it('approve 传 user_name(花名) query（同 requestJoin 契约，审批人随 user_id 写入工单）', async () => {
    // 能力命中花名缓存（不调 loadIdentities）。
    setUserIdentity({ userId: '900003', displayName: '示例用户' });
    wc.submitWorkOrderApproval.mockResolvedValue({ success: true, data: {} });
    await workOrderService.approve(30001);
    expect(wc.submitWorkOrderApproval).toHaveBeenCalledWith(
      30001,
      { decision: 'APPROVED', review_remark: null },
      { user_id: '900003', user_name: '示例用户' },
    );
  });

  it('getDetail 注入 user_id', async () => {
    wc.getWorkOrderDetail.mockResolvedValue({ success: true, data: { work_order_id: 30001, status: 'PENDING' } });
    await workOrderService.getDetail(30001);
    expect(wc.getWorkOrderDetail).toHaveBeenCalledWith(30001, { user_id: '900003' });
  });
});

describe('审批详情分类不依赖可选事件字段', () => {
  it.each([undefined, 'SKILL_COLLABORATOR_APPLIED', 'FUTURE_APPLIED'])(
    '列表与详情保持审批身份：event_type=%s',
    async (eventType) => {
      wc.listWorkOrders.mockResolvedValue({
        data: { items: [{ item_type: 'APPROVAL', work_order_id: 30001, event_type: eventType }] },
      });
      wc.getWorkOrderDetail.mockResolvedValue({
        data: {
          work_order_id: 30001,
          event_type: eventType,
          status: 'APPROVED',
          can_approve: false,
          content: { applicant_name: '申请者', reason: '需要编辑权限' },
          review_remark: '同意申请',
        },
      });
      const list = await workOrderService.list({ view: 'processed', category: 'APPROVAL' });
      const detail = await workOrderService.getDetail(30001);
      expect(detail.data?.itemType).toBe(list.data?.items[0].itemType);
      expect(detail.data).toMatchObject({
        itemType: 'APPROVAL',
        typeLabel: eventType === 'SKILL_COLLABORATOR_APPLIED' ? '申请编辑权限' : '审批类',
        applicantName: '申请者',
        applyReason: '需要编辑权限',
        reviewRemark: '同意申请',
      });
    },
  );

  it('无详情数据时不合成工单', async () => {
    wc.getWorkOrderDetail.mockResolvedValue({ data: null });
    expect((await workOrderService.getDetail(30001)).data).toBeUndefined();
  });
});


it('returns the terminal remark when approval closes a missing-Bot request', async () => {
  wc.submitWorkOrderApproval.mockResolvedValue({
    data: { status: 'REJECTED', review_remark: '相关 Bot 已不存在，该好友申请已失效' },
  });
  expect(await workOrderService.approve(681)).toEqual({
    data: true, notice: '相关 Bot 已不存在，该好友申请已失效',
  });
});
