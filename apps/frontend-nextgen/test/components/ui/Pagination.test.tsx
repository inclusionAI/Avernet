/** @jest-environment jsdom */

import { Pagination } from '@/components/ui';
import '@testing-library/jest-dom';
import { fireEvent, render } from '@testing-library/react';

describe('Pagination', () => {
  it('默认不渲染跳页输入（向后兼容）', () => {
    const { container } = render(<Pagination current={1} pageSize={10} total={100} onChange={() => {}} />);
    expect(container.querySelector('input')).toBeNull();
  });

  it('渲染信息文案、数字页码与上/下一页按钮', () => {
    const { container, getByLabelText } = render(
      <Pagination current={2} pageSize={10} total={100} onChange={() => {}} />,
    );
    expect(container.textContent).toContain('共 100 条');
    expect(getByLabelText('第 1 页')).toBeInTheDocument();
    expect(getByLabelText('第 2 页')).toHaveAttribute('aria-current', 'page');
    expect(getByLabelText('上一页')).toBeEnabled();
    expect(getByLabelText('下一页')).toBeEnabled();
  });

  it('点击数字页码触发 onChange，当前页点击不重复触发', () => {
    const onChange = jest.fn();
    const { getByLabelText } = render(<Pagination current={2} pageSize={10} total={30} onChange={onChange} />);
    fireEvent.click(getByLabelText('第 3 页'));
    expect(onChange).toHaveBeenCalledWith(3);
    fireEvent.click(getByLabelText('第 2 页'));
    expect(onChange).not.toHaveBeenCalledWith(2);
  });

  it('长列表折叠中间页码为省略号', () => {
    const { getByLabelText, getByText, queryByLabelText } = render(
      <Pagination current={1} pageSize={10} total={1000} onChange={() => {}} />,
    );
    expect(getByLabelText('第 1 页')).toBeInTheDocument();
    expect(getByLabelText('第 100 页')).toBeInTheDocument();
    expect(getByText('…')).toBeInTheDocument();
    expect(queryByLabelText('第 50 页')).not.toBeInTheDocument();
  });

  it('翻页按钮带手型，禁用态退回 not-allowed', () => {
    const { getByLabelText } = render(<Pagination current={1} pageSize={10} total={100} onChange={() => {}} />);
    const prev = getByLabelText('上一页');
    expect(prev).toHaveClass('cursor-pointer');
    expect(prev).toBeDisabled();
    expect(prev).toHaveClass('disabled:cursor-not-allowed');

    const next = getByLabelText('下一页');
    expect(next).toHaveClass('cursor-pointer');
    expect(next).toBeEnabled();
  });

  it('showQuickJumper 渲染跳页输入框和 Go 按钮', () => {
    const { getByLabelText, getByText } = render(
      <Pagination current={1} pageSize={10} total={100} onChange={() => {}} showQuickJumper />,
    );
    expect(getByLabelText('跳至页码')).toBeInTheDocument();
    expect(getByText('Go')).toBeInTheDocument();
  });

  it('点击 Go 跳转到指定页并清空输入框', () => {
    const onChange = jest.fn();
    const { getByLabelText, getByText } = render(
      <Pagination current={1} pageSize={10} total={100} onChange={onChange} showQuickJumper />,
    );
    const input = getByLabelText('跳至页码') as HTMLInputElement;
    fireEvent.change(input, { target: { value: '5' } });
    fireEvent.click(getByText('Go'));
    expect(onChange).toHaveBeenCalledWith(5);
    expect(input.value).toBe('');
  });

  it('回车也可触发跳转', () => {
    const onChange = jest.fn();
    const { getByLabelText } = render(
      <Pagination current={1} pageSize={10} total={100} onChange={onChange} showQuickJumper />,
    );
    const input = getByLabelText('跳至页码');
    fireEvent.change(input, { target: { value: '3' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onChange).toHaveBeenCalledWith(3);
  });

  it('越界页码钳制到末页', () => {
    const onChange = jest.fn();
    const { getByLabelText, getByText } = render(
      <Pagination current={1} pageSize={10} total={30} onChange={onChange} showQuickJumper />,
    );
    fireEvent.change(getByLabelText('跳至页码'), { target: { value: '99' } });
    fireEvent.click(getByText('Go'));
    expect(onChange).toHaveBeenCalledWith(3);
  });

  it('非法输入（非数字/0/负数/小数/空）不触发跳转且清空', () => {
    const onChange = jest.fn();
    const { getByLabelText, getByText } = render(
      <Pagination current={1} pageSize={10} total={100} onChange={onChange} showQuickJumper />,
    );
    const input = getByLabelText('跳至页码') as HTMLInputElement;
    for (const value of ['abc', '0', '-2', '1.5', '']) {
      fireEvent.change(input, { target: { value } });
      fireEvent.click(getByText('Go'));
    }
    expect(onChange).not.toHaveBeenCalled();
    expect(input.value).toBe('');
  });

  it('目标页等于当前页时不触发 onChange', () => {
    const onChange = jest.fn();
    const { getByLabelText, getByText } = render(
      <Pagination current={4} pageSize={10} total={100} onChange={onChange} showQuickJumper />,
    );
    fireEvent.change(getByLabelText('跳至页码'), { target: { value: '4' } });
    fireEvent.click(getByText('Go'));
    expect(onChange).not.toHaveBeenCalled();
  });

  it('total=0 不渲染', () => {
    const { container } = render(
      <Pagination current={1} pageSize={10} total={0} onChange={() => {}} showQuickJumper />,
    );
    expect(container.textContent).toBe('');
  });
});


it('can hide the total while retaining pagination boundaries', () => {
  const onChange = jest.fn();
  const { queryByText, getByLabelText, rerender } = render(
    <Pagination current={1} pageSize={10} total={12} showTotal={false} onChange={onChange} />,
  );
  expect(queryByText(/共 12 条/)).not.toBeInTheDocument();
  fireEvent.click(getByLabelText('下一页'));
  expect(onChange).toHaveBeenCalledWith(2);
  rerender(<Pagination current={2} pageSize={10} total={12} showTotal={false} onChange={onChange} />);
  expect(getByLabelText('下一页')).toBeDisabled();
  expect(getByLabelText('上一页')).toBeEnabled();
});
