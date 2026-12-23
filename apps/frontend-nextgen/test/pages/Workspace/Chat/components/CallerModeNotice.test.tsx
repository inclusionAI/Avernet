/** @jest-environment jsdom */
import { fireEvent, render, screen } from '@testing-library/react';
import { CallerModeNotice } from '@/pages/Workspace/Chat/components/CallerModeNotice';

// 父组件只在 callType === 'caller' 时挂载本组件，非 caller Bot 不显示由父级门控；
// 本文件覆盖组件自身三态。仓库未接入 jest-dom，断言使用原生匹配器。
it('首次会话创建在途时显示容器部署等待提示', () => {
  render(<CallerModeNotice pending />);
  expect(screen.getByRole('status').textContent).toContain('首次会话');
});

it('创建失败时显示失败原因并提供重试', () => {
  const onRetry = jest.fn();
  render(<CallerModeNotice pending={false} error="容器启动超时" onRetry={onRetry} />);
  expect(screen.getByRole('alert').textContent).toContain('容器启动超时');
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(onRetry).toHaveBeenCalledTimes(1);
});

it('没有重试回调时不渲染重试按钮', () => {
  render(<CallerModeNotice pending={false} error="失败" />);
  expect(screen.getByRole('alert').textContent).toContain('失败');
  expect(screen.queryByRole('button')).toBeNull();
});

it('空闲时显示 Caller 模式常驻说明，且不出现等待或失败态', () => {
  render(<CallerModeNotice pending={false} />);
  expect(screen.getByText(/只显示你本人发起的会话/)).toBeTruthy();
  expect(screen.queryByRole('status')).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
});
