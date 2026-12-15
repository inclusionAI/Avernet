/** @jest-environment jsdom */
import { PublishFailureDetailModal, PublishFailureNotice } from '@/components/BotWorkshop/BotCard/PublishFailureDetail';
import type { PublishFailure, ServicePublication } from '@/domain/botEditor';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, within } from '@testing-library/react';

const failure: PublishFailure = {
  code: 'DEPLOYMENT_FAILED',
  message: 'Authorization: Bearer secret-token /tmp/private.log',
  step: 'deploy',
  action: 'publish_online',
  stage: 'online',
  occurredAt: '2026-12-14T10:00:00Z',
  workflowId: '12',
  operationId: 'op-1',
  failedCount: 1,
  devices: [
    {
      instanceId: 'DEVICE-1',
      code: 'FILE_SYNC_FAILED',
      message: 'rsync failed token=secret-token',
      execution: 'executed',
      exitCode: 1,
    },
  ],
};

const publication: ServicePublication = {
  publicationId: 17,
  cardId: 'bot-1:17',
  version: 2,
  status: 'deploying',
  internalStatus: 'failed',
  availableActions: ['retry'],
  deployment: {
    action: 'publish_online',
    target: 'running',
    status: 'failed',
    errorMessage: failure.message,
    failure,
  },
  createdAt: '',
  updatedAt: '',
};

test('状态菜单摘要展示固定安全文案，不回显原始 message', () => {
  const onOpenDetail = jest.fn();
  render(<PublishFailureNotice publication={publication} onOpenDetail={onOpenDetail} />);
  expect(screen.getByText('部署失败')).toBeInTheDocument();
  expect(screen.getByText(/请检查目标环境是否可用/)).toBeInTheDocument();
  expect(screen.queryByText(/secret-token/)).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '查看失败详情' }));
  expect(onOpenDetail).toHaveBeenCalledWith(expect.objectContaining({ code: 'DEPLOYMENT_FAILED' }), publication);
});

test('失败详情弹窗展示阶段/错误码/实例明细且不泄露原始文案', () => {
  render(
    <PublishFailureDetailModal
      open
      onOpenChange={jest.fn()}
      botName="服务 Bot"
      publication={publication}
      failure={failure}
    />,
  );
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByText('Bot 发布失败原因')).toBeInTheDocument();
  expect(within(dialog).getByText('部署失败，详细原因不可用。')).toBeInTheDocument();
  expect(within(dialog).getByText(/阶段：部署阶段/)).toBeInTheDocument();
  expect(within(dialog).getByText(/环境：线上环境/)).toBeInTheDocument();
  expect(within(dialog).getByText('DEVICE-1')).toBeInTheDocument();
  expect(within(dialog).getByText('发布文件同步失败')).toBeInTheDocument();
  expect(within(dialog).queryByText(/secret-token/)).not.toBeInTheDocument();
});
