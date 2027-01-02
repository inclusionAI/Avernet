/** @jest-environment jsdom */

import WorkOrderCard from '@/components/Admin/WorkOrderCard';
import { mapWorkOrderDto } from '@/domain/admin/mappers';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

const buildWorkOrder = (overrides: Record<string, unknown> = {}) =>
  mapWorkOrderDto({
    item_id: 'WORK_ORDER_30001',
    item_type: 'APPROVAL',
    work_order_id: 30001,
    notification_id: 40001,
    biz_type: 'SPACE_JOIN',
    biz_id: '10001',
    event_type: 'SPACE_JOIN_APPLIED',
    title: '空间加入申请待审批',
    content: '用户「张三」申请加入空间「风控团队」，请及时处理。',
    status: 'PENDING',
    can_approve: true,
    gmt_modified: '2026-08-12T11:58:00+08:00',
    ...overrides,
  }).item;

describe('WorkOrderCard 详情入口', () => {
  it('待审批的审批类只给出同意 + 驳回，不固定展示查看按钮', () => {
    render(<WorkOrderCard workOrder={buildWorkOrder()} />);

    expect(screen.queryByRole('button', { name: '查看' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '同意' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '驳回' })).toBeInTheDocument();
  });

  it('同意为主按钮（primary 实心）而驳回为线框（outline），主次操作视觉分明', () => {
    // Dima 2026120100121131306：列表「同意/驳回」同为线框导致区分不明显，恢复同意 primary / 驳回 outline。
    render(<WorkOrderCard workOrder={buildWorkOrder()} />);

    expect(screen.getByRole('button', { name: '同意' })).toHaveClass('bg-primary');
    expect(screen.getByRole('button', { name: '驳回' })).toHaveClass('border-input');
  });

  it('驳回走弹窗收集必填理由后回调 onReject', () => {
    const onReject = jest.fn().mockResolvedValue(true);
    render(<WorkOrderCard workOrder={buildWorkOrder()} onReject={onReject} />);

    fireEvent.click(screen.getByRole('button', { name: '驳回' }));
    fireEvent.change(screen.getByPlaceholderText('请填写驳回理由，将告知申请人'), {
      target: { value: '本期名额已满' },
    });
    fireEvent.click(screen.getByRole('button', { name: '确认驳回' }));

    expect(onReject).toHaveBeenCalledWith(30001, '本期名额已满');
  });

  it('已驳回的审批类只展示状态文字，不固定展示查看按钮', () => {
    render(
      <WorkOrderCard
        workOrder={buildWorkOrder({ status: 'REJECTED', can_approve: false, review_remark: '暂不开放' })}
      />,
    );

    expect(screen.getByText('已驳回')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '查看' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '同意' })).not.toBeInTheDocument();
  });

  it('已通过的审批类只展示状态文字，不固定展示查看按钮', () => {
    render(<WorkOrderCard workOrder={buildWorkOrder({ status: 'APPROVED', can_approve: false })} />);

    expect(screen.getByText('已同意')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '查看' })).not.toBeInTheDocument();
  });

  it('好友申请审批卡片同时展示发起人、被申请 Bot 与 Owner', () => {
    render(
      <WorkOrderCard
        workOrder={buildWorkOrder({
          biz_type: 'BOT_FRIEND',
          event_type: 'BOT2BOT_FRIEND_APPLIED',
          title: 'Bot 好友申请待审批',
          content: {
            text: '我的星耀计划2作业申请添加你的 Bot「赛博念念」为好友，请及时处理。',
            applicant_actor_id: 'bot_1001',
            applicant_name: '我的星耀计划2作业',
            target_bot_id: 'bot_2001',
            target_bot_name: '赛博念念',
            target_owner_user_id: '447147',
            target_owner_name: '李四',
          },
        })}
      />,
    );

    expect(screen.getByText('发起 Bot')).toBeInTheDocument();
    expect(screen.getByText('我的星耀计划2作业')).toBeInTheDocument();
    expect(screen.getByText('被申请 Bot')).toBeInTheDocument();
    expect(screen.getByText('赛博念念')).toBeInTheDocument();
    expect(screen.getByText('Bot 归属')).toBeInTheDocument();
    expect(screen.getByText('李四')).toBeInTheDocument();
  });

  it('人机好友申请卡片展示发起人姓名与账号标识', () => {
    render(
      <WorkOrderCard
        workOrder={buildWorkOrder({
          biz_type: 'BOT_FRIEND',
          event_type: 'HUMAN2BOT_FRIEND_APPLIED',
          title: '人机好友申请待审批',
          content: {
            text: '张三申请添加你的 Bot「赛博念念」为好友，请及时处理。',
            applicant_actor_id: 'human_1001',
            applicant_name: '张三',
            applicant_user_id: '1001',
            target_bot_id: 'bot_2001',
            target_bot_name: '赛博念念',
            target_owner_user_id: '447147',
            target_owner_name: '李四',
          },
        })}
      />,
    );

    expect(screen.getByText('发起人')).toBeInTheDocument();
    expect(screen.getByText('张三')).toBeInTheDocument();
    expect(screen.getByText(/账号 1001/)).toBeInTheDocument();
  });

  it('通知正文保留原始换行且不做单行截断', () => {
    const text =
      '群：测试消息视角1（ID：bcs_grp_44cfd103f69941f0a922d0a55dc3b40b）\n' +
      '会话：新会话（ID：bcs_grp_44cfd103f69941f0a922d0a55dc3b40b:c039b5b3）\n' +
      '皮皮虾: 章梧 你好呀！👋 这是 at 你的测试消息~\n\nat 功能正常工作 ✅';

    render(
      <WorkOrderCard
        workOrder={buildWorkOrder({
          item_type: 'NOTICE',
          event_type: 'GROUP_MESSAGE_AT',
          content: { text },
          can_approve: false,
        })}
      />,
    );

    const content = screen.getByText((_, element) => element?.tagName === 'DIV' && element.textContent === text);
    expect(content).toHaveClass('whitespace-pre-wrap', 'break-words');
    expect(content).not.toHaveClass('truncate');
  });

  it('通知类未查看时显示查看', () => {
    render(
      <WorkOrderCard
        workOrder={buildWorkOrder({
          item_type: 'NOTICE',
          event_type: 'SPACE_JOIN_REVIEWED',
          status: 'REJECTED',
          can_approve: false,
        })}
      />,
    );

    expect(screen.getByRole('button', { name: '查看' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '同意' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
  });

  it('未查看通知点击查看回传整条工单，供容器按 itemType 选详情端点', () => {
    const onView = jest.fn();
    const wo = buildWorkOrder({ item_type: 'NOTICE', event_type: 'SPACE_JOIN_REVIEWED', can_approve: false });
    render(<WorkOrderCard workOrder={wo} onView={onView} />);

    fireEvent.click(screen.getByRole('button', { name: '查看' }));

    expect(onView).toHaveBeenCalledWith(wo);
  });

  it('通知类已查看后直接展示已查看，不再展示查看按钮', () => {
    render(
      <WorkOrderCard
        workOrder={buildWorkOrder({
          item_type: 'NOTICE',
          event_type: 'SPACE_JOIN_REVIEWED',
          can_approve: false,
          is_read: true,
        })}
      />,
    );

    expect(screen.getByText('已查看')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '查看' })).not.toBeInTheDocument();
  });

  it('canAct=false（缺 identity 只读）时未读通知查看按钮禁用', () => {
    render(
      <WorkOrderCard
        workOrder={buildWorkOrder({ item_type: 'NOTICE', event_type: 'SPACE_JOIN_REVIEWED', can_approve: false })}
        canAct={false}
      />,
    );

    expect(screen.getByRole('button', { name: '查看' })).toBeDisabled();
  });
});

describe('通知列表不再展示分类图标', () => {
  it.each(['APPROVAL', 'NOTIFICATION'])('%s 保留类型文字但不渲染图标', (itemType) => {
    const { container } = render(<WorkOrderCard workOrder={buildWorkOrder({ item_type: itemType })} />);
    expect(screen.getByText(itemType === 'APPROVAL' ? '审批类' : '通知类')).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
  });
});
