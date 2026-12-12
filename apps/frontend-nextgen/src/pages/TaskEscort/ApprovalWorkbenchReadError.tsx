import { Button, Empty } from '@/components/ui';
import { extractErrorMessage, getErrorStatus } from '@/utils/requestErrorHandler';

export function ApprovalWorkbenchReadError({
  error,
  view,
  onRetry,
}: {
  error: unknown;
  view: 'list' | 'detail';
  onRetry: () => void;
}) {
  const detail = view === 'detail';
  const status = getErrorStatus(error);
  const description = extractErrorMessage(error, detail ? '审批详情暂不可用。' : '审批服务暂不可用，请刷新重试。');
  let title = detail ? '审批详情读取失败' : '审批读取失败';
  if (status === 401) title = detail ? '请先登录' : '请先登录后查看审批';
  if (status === 403) {
    // The approval API distinguishes its origin rejection by this exact message, not a separate status code.
    title =
      description === '审批请求来源不可信' ? '审批请求来源被拒绝' : detail ? '无权查看此审批' : '无权访问审批工作台';
  }
  if (status === 404 && detail) title = '审批记录不存在';
  return (
    <div role="alert">
      <Empty
        title={title}
        description={description}
        action={
          <Button variant="outline" onClick={onRetry}>
            {detail ? '重新读取详情' : '重试读取'}
          </Button>
        }
      />
    </div>
  );
}
