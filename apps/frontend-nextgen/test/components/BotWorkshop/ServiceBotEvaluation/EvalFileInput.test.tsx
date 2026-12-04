/** @jest-environment jsdom */
import { EvalFileInput } from '@/components/BotWorkshop/ServiceBotEvaluation/EvalFileInput';
import { fireEvent, render, screen } from '@testing-library/react';

test('样本集上传提示展示支持的文件类型', () => {
  render(
    <EvalFileInput
      label="评测样本集"
      supportedFileTypes="JSONL、CSV、Excel"
      onSelect={jest.fn()}
    />,
  );

  expect(screen.getByText(/JSONL、CSV、Excel/)).toBeTruthy();
});

test('报告上传提示展示支持的文件类型', () => {
  render(
    <EvalFileInput
      label="评测结果报告"
      supportedFileTypes="HTML、Markdown、JSON、TXT、PDF、Excel、Word"
      onSelect={jest.fn()}
    />,
  );

  expect(screen.getByText(/HTML、Markdown、JSON、TXT、PDF、Excel、Word/)).toBeTruthy();
});

test('未传入 supportedFileTypes 时不展示支持类型文案', () => {
  render(<EvalFileInput label="评测目标文件" onSelect={jest.fn()} />);

  expect(screen.queryByText(/支持文件类型/)).toBeNull();
});

test('认证处理中禁用文件选择和单个文件删除', () => {
  const onFileRemove = jest.fn();
  render(
    <EvalFileInput
      label="评测样本集"
      disabled
      files={[new File(['sample'], 'sample.jsonl')]}
      multiple
      onFileRemove={onFileRemove}
    />,
  );

  const input = screen.getByLabelText('评测样本集') as HTMLInputElement;
  expect(input.disabled).toBe(true);

  const removeButton = screen.getByRole('button', { name: '移除文件：sample.jsonl' }) as HTMLButtonElement;
  expect(removeButton.disabled).toBe(true);
  fireEvent.click(removeButton);
  expect(onFileRemove).not.toHaveBeenCalled();
});
