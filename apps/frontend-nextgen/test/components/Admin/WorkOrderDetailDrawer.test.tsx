/** @jest-environment jsdom */

import WorkOrderDetailDrawer from '@/components/Admin/WorkOrderTabs/WorkOrderDetailDrawer';
import { mapWorkOrderDto } from '@/domain/admin/mappers';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const noop = () => undefined;

const buildWorkOrder = (overrides: Record<string, unknown> = {}) =>
  mapWorkOrderDto({
    item_id: 'WORK_ORDER_30001',
    item_type: 'APPROVAL',
    work_order_id: 30001,
    work_order_no: 'WO202608120001',
    notification_id: 40001,
    biz_type: 'SPACE_JOIN',
    biz_id: '10001',
    event_type: 'SPACE_JOIN_APPLIED',
    title: '空间加入申请待审批',
    content: '用户「张三」申请加入空间「风控团队」，请及时处理。',
    status: 'PENDING',
    apply_reason: '申请加入空间参与 Skill 建设',
    reviewer_user_id: 'zhangsan.zs',
    can_approve: true,
    gmt_modified: '2026-08-12T11:58:00+08:00',
    ...overrides,
  }).item;

describe('WorkOrderDetailDrawer 审批类补充字段', () => {
  it('审批结果显示审批类标签，但仍保留通知已读语义', () => {
    const detail = buildWorkOrder({
      item_type: 'NOTICE',
      notification_category: 'APPROVAL',
      event_type: 'SPACE_JOIN_REVIEWED',
      is_read: true,
    });
    render(<WorkOrderDetailDrawer open loading={false} detail={detail} onClose={noop} onNextUnread={noop} />);
    expect(screen.getByText('审批类')).toBeInTheDocument();
    expect(screen.queryByText('审批通知')).not.toBeInTheDocument();
    expect(screen.getByText('此通知已标记为已读')).toBeInTheDocument();
    expect(screen.queryByText('申请理由')).not.toBeInTheDocument();
  });

  it('Skill 审批详情显示编辑权限标签和审批字段，而非通知提示', () => {
    const detail = buildWorkOrder({
      item_type: undefined,
      event_type: 'SKILL_COLLABORATOR_APPLIED',
      review_remark: '同意申请',
    });
    render(<WorkOrderDetailDrawer open loading={false} detail={detail} onClose={noop} onNextUnread={noop} />);
    expect(screen.getByText('审批类')).toHaveClass('bg-muted', 'text-muted-foreground');
    expect(screen.getByText('申请理由')).toBeInTheDocument();
    expect(screen.getByText('同意申请')).toBeInTheDocument();
    expect(screen.queryByText(/此通知/)).not.toBeInTheDocument();
  });

  it('渲染 content + 申请理由 / 审批意见 / 审批人（行内截断看不到的字段）', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ review_remark: '本期名额已满，下个迭代再申请' })}
        onClose={noop}
        onNextUnread={noop}
      />,
    );

    expect(screen.getByText('用户「张三」申请加入空间「风控团队」，请及时处理。')).toBeInTheDocument();
    expect(screen.getByText('申请加入空间参与 Skill 建设')).toBeInTheDocument();
    expect(screen.getByText('本期名额已满，下个迭代再申请')).toBeInTheDocument();
    expect(screen.getByText('zhangsan.zs')).toBeInTheDocument();
  });

  it('通知类驳回详情正文保留「拒绝原因」换行', () => {
    const detail = buildWorkOrder({
      item_type: 'NOTICE',
      notification_category: 'NOTICE',
      event_type: 'HUMAN2BOT_FRIEND_REVIEWED',
      title: 'Bot 好友申请已驳回',
      content: '审批人已驳回你添加 Bot「目标Bot」的好友申请。\n拒绝原因：不开放',
      status: 'REJECTED',
      apply_reason: null,
      reviewer_user_id: null,
      review_remark: '不开放',
      is_read: true,
    });
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={detail}
        onClose={noop}
        onNextUnread={noop}
      />,
    );

    const body = screen.getByText((_, element) => element?.tagName === 'DIV' && element.textContent === detail.content);
    expect(body).toHaveClass('whitespace-pre-wrap');
    expect(body.textContent).toContain('拒绝原因：不开放');
  });

  it('详情(content 为对象)渲染 申请人 / 申请理由 / 合成 content；PENDING 不渲染审批人/审批意见', () => {
    // 真实详情 VO：无 item_type、无顶层 apply_reason/applicant_user_id，content 为结构化对象
    const detail = buildWorkOrder({
      item_type: undefined,
      apply_reason: undefined,
      content: {
        space_id: 6,
        space_name: '测试空间2',
        applicant_user_id: '146836',
        applicant_name: '146836',
        reason: 'test',
      },
      reviewer_user_id: null,
      review_remark: null,
      reviewed_at: null,
      can_approve: false,
    });
    render(<WorkOrderDetailDrawer open loading={false} detail={detail} onClose={noop} onNextUnread={noop} />);

    // body content 为对象 → 抽屉改 JSON 原样展示，不再渲染合成文案
    expect(document.body.textContent).toContain(
      JSON.stringify(
        {
          space_id: 6,
          space_name: '测试空间2',
          applicant_user_id: '146836',
          applicant_name: '146836',
          reason: 'test',
        },
        null,
        2,
      ),
    );
    expect(screen.getByText('申请人')).toBeInTheDocument();
    expect(screen.getByText('146836')).toBeInTheDocument();
    expect(screen.getByText('test')).toBeInTheDocument();
    // PENDING：审批人/审批意见/审批时间整行不渲染
    expect(screen.queryByText('审批人')).not.toBeInTheDocument();
    expect(screen.queryByText('审批意见')).not.toBeInTheDocument();
  });

  it('新设计不再展示工单编号（精简为申请人 / 申请理由 / 审批人 / 审批意见 / 审批时间）', () => {
    render(<WorkOrderDetailDrawer open loading={false} detail={buildWorkOrder()} onClose={noop} onNextUnread={noop} />);

    expect(screen.queryByText('WO202608120001')).not.toBeInTheDocument();
  });

  it('空值字段整行不渲染', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ apply_reason: null })}
        onClose={noop}
        onNextUnread={noop}
      />,
    );

    expect(screen.queryByText('申请理由')).not.toBeInTheDocument();
    expect(screen.queryByText('审批意见')).not.toBeInTheDocument();
  });

  it('通知 content.text 的换行按纯文本格式完整渲染', () => {
    const text =
      '群：测试消息视角1（ID：bcs_grp_44cfd103f69941f0a922d0a55dc3b40b）\n' +
      '会话：新会话（ID：bcs_grp_44cfd103f69941f0a922d0a55dc3b40b:c039b5b3）\n' +
      '皮皮虾: 章梧 你好呀！👋 这是 at 你的测试消息~\n\nat 功能正常工作 ✅';
    const detail = buildWorkOrder({
      item_type: 'NOTICE',
      event_type: 'GROUP_MESSAGE_AT',
      content: { text },
    });

    render(<WorkOrderDetailDrawer open loading={false} detail={detail} onClose={noop} onNextUnread={noop} />);

    const content = screen.getByText((_, element) => element?.tagName === 'DIV' && element.textContent === text);
    expect(content).toHaveClass('whitespace-pre-wrap', 'break-words');
    expect(screen.queryByText('JSON')).not.toBeInTheDocument();
  });

  it('通知类不渲染审批补充字段，渲染未读提示文案', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({
          item_type: 'NOTICE',
          event_type: 'SPACE_JOIN_REVIEWED',
          title: '空间加入申请未通过',
          content: '你加入空间「风控团队」的申请未通过。驳回原因：本期名额已满',
        })}
        onClose={noop}
        onNextUnread={noop}
      />,
    );

    expect(screen.getByText('你加入空间「风控团队」的申请未通过。驳回原因：本期名额已满')).toBeInTheDocument();
    expect(screen.queryByText('申请理由')).not.toBeInTheDocument();
    expect(screen.getByText('此通知尚未阅读，标记已读后将移动到「已处理」')).toBeInTheDocument();
  });

  it('空 content 显示占位', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ content: null })}
        onClose={noop}
        onNextUnread={noop}
      />,
    );

    expect(screen.getByText('（暂无内容）')).toBeInTheDocument();
  });
});

describe('WorkOrderDetailDrawer 已读与未读导航', () => {
  it('已读通知头部展示「已查看」Tag 并提示已读', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ item_type: 'NOTICE', event_type: 'SPACE_JOIN_REVIEWED', is_read: true })}
        onClose={noop}
        onNextUnread={noop}
      />,
    );

    expect(screen.getByText('已查看')).toBeInTheDocument();
    expect(screen.getByText('此通知已标记为已读')).toBeInTheDocument();
  });

  it('「下一条未读」仅在通知类且有 nextUnread 时出现；审批类即使有 nextUnread 也不出现', () => {
    const notif = buildWorkOrder({ item_type: 'NOTICE', event_type: 'SPACE_JOIN_REVIEWED' });
    const anotherNotif = buildWorkOrder({
      item_type: 'NOTICE',
      event_type: 'SPACE_MEMBER_ADDED',
      work_order_id: 30002,
    });

    const { rerender } = render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={notif}
        nextUnread={anotherNotif}
        onClose={noop}
        onNextUnread={noop}
      />,
    );
    expect(screen.getByRole('button', { name: '下一条未读' })).toBeInTheDocument();

    // 审批类即使给了 nextUnread，也不出现「下一条未读」
    rerender(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder()}
        nextUnread={anotherNotif}
        onClose={noop}
        onNextUnread={noop}
      />,
    );
    expect(screen.queryByRole('button', { name: '下一条未读' })).not.toBeInTheDocument();
  });

  it('open=false 时抽屉不渲染详情内容', () => {
    render(<WorkOrderDetailDrawer open={false} loading={false} detail={null} onClose={noop} onNextUnread={noop} />);

    expect(screen.queryByText('空间加入申请待审批')).not.toBeInTheDocument();
  });
});

describe('WorkOrderDetailDrawer JSON 负载块（JsonBlock）', () => {
  it('长 JSON 默认折叠但不丢内容：头部渲染标题/复制，点「展开」后可「收起」', () => {
    // > 12 行的 content 对象，触发折叠
    const bigContent = Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`field_${i}`, `value_${i}`]));
    const detail = buildWorkOrder({ content: bigContent });
    render(<WorkOrderDetailDrawer open loading={false} detail={detail} onClose={noop} onNextUnread={noop} />);

    expect(screen.getByText('JSON')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '复制 JSON' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '展开' })).toBeInTheDocument();

    // 折叠只裁视觉，不裁 DOM：原文（含换行缩进）仍完整在文档中
    expect(document.body.textContent).toContain(JSON.stringify(bigContent, null, 2));

    fireEvent.click(screen.getByRole('button', { name: '展开' }));
    expect(screen.getByRole('button', { name: '收起' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '展开' })).not.toBeInTheDocument();
  });

  it('行数少的 JSON 原样展示，不出现展开/收起', () => {
    const detail = buildWorkOrder({
      content: { space_id: 6, space_name: '测试空间2', reason: 'test' },
    });
    render(<WorkOrderDetailDrawer open loading={false} detail={detail} onClose={noop} onNextUnread={noop} />);

    expect(document.body.textContent).toContain(
      JSON.stringify({ space_id: 6, space_name: '测试空间2', reason: 'test' }, null, 2),
    );
    expect(screen.queryByRole('button', { name: '展开' })).not.toBeInTheDocument();
  });
});

describe('WorkOrderDetailDrawer session_url 外链', () => {
  it('content 含 session_url 时渲染「打开会话」外链按钮（新标签页打开，href 正确）', () => {
    const detail = buildWorkOrder({
      item_type: undefined,
      event_type: 'SPACE_JOIN_APPLIED',
      content: { space_name: '风控团队', session_url: 'https://chat.example.com/s/abc123' },
    });
    render(<WorkOrderDetailDrawer open loading={false} detail={detail} onClose={noop} onNextUnread={noop} />);

    const link = screen.getByRole('link', { name: '打开会话' });
    expect(link).toHaveAttribute('href', 'https://chat.example.com/s/abc123');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('无 session_url 时不渲染「打开会话」外链按钮', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ content: '纯文本通知，无会话链接' })}
        onClose={noop}
        onNextUnread={noop}
      />,
    );

    expect(screen.queryByRole('link', { name: '打开会话' })).not.toBeInTheDocument();
  });
});

describe('WorkOrderDetailDrawer 详情页审批操作', () => {
  // Dima 2026120100121131306：进入详情页后无操作按钮，PENDING 可审批时补「同意/驳回」。
  it('PENDING 可审批详情渲染 同意(primary)/驳回(outline) 按钮；样式与列表主次一致', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder()}
        onClose={noop}
        onNextUnread={noop}
        onApprove={jest.fn()}
        onReject={jest.fn()}
      />,
    );

    expect(screen.getByRole('button', { name: '同意' })).toHaveClass('bg-primary');
    expect(screen.getByRole('button', { name: '驳回' })).toHaveClass('border-input');
  });

  it('点击同意回调 onApprove(workOrderId)，成功后关闭抽屉', async () => {
    const onApprove = jest.fn().mockResolvedValue(true);
    const onClose = jest.fn();
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder()}
        onClose={onClose}
        onNextUnread={noop}
        onApprove={onApprove}
        onReject={jest.fn()}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '同意' }));
    expect(onApprove).toHaveBeenCalledWith(30001);
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('onApprove 返回 false（失败）时留在详情页不关闭', async () => {
    const onApprove = jest.fn().mockResolvedValue(false);
    const onClose = jest.fn();
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder()}
        onClose={onClose}
        onNextUnread={noop}
        onApprove={onApprove}
        onReject={jest.fn()}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '同意' }));
    await waitFor(() => expect(onApprove).toHaveBeenCalledTimes(1));
    expect(onClose).not.toHaveBeenCalled();
  });

  it('驳回走弹窗收集必填理由，确认后回调 onReject 并关闭抽屉', async () => {
    const onReject = jest.fn().mockResolvedValue(true);
    const onClose = jest.fn();
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder()}
        onClose={onClose}
        onNextUnread={noop}
        onApprove={jest.fn()}
        onReject={onReject}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '驳回' }));
    const textarea = await screen.findByPlaceholderText('请填写驳回理由，将告知申请人');
    fireEvent.change(textarea, { target: { value: '本期名额已满' } });
    fireEvent.click(screen.getByRole('button', { name: '确认驳回' }));

    expect(onReject).toHaveBeenCalledWith(30001, '本期名额已满');
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it('已处理（APPROVED）或无审批权限的详情不渲染操作按钮', () => {
    const { rerender } = render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ status: 'APPROVED', can_approve: false })}
        onClose={noop}
        onNextUnread={noop}
        onApprove={jest.fn()}
        onReject={jest.fn()}
      />,
    );

    expect(screen.queryByRole('button', { name: '同意' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();

    // 无审批权限的 PENDING 同样只读
    rerender(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ can_approve: false })}
        onClose={noop}
        onNextUnread={noop}
        onApprove={jest.fn()}
        onReject={jest.fn()}
      />,
    );
    expect(screen.queryByRole('button', { name: '同意' })).not.toBeInTheDocument();
  });

  it('通知类详情不渲染审批操作按钮', () => {
    render(
      <WorkOrderDetailDrawer
        open
        loading={false}
        detail={buildWorkOrder({ item_type: 'NOTICE', event_type: 'SPACE_JOIN_REVIEWED', can_approve: false })}
        onClose={noop}
        onNextUnread={noop}
        onApprove={jest.fn()}
        onReject={jest.fn()}
      />,
    );

    expect(screen.queryByRole('button', { name: '同意' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '驳回' })).not.toBeInTheDocument();
  });
});
