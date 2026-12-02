/** @jest-environment jsdom */
import type { TodoArtifact } from '@/domain/todos/models';
import { TodoArtifactList } from '@/pages/Lab/Todos/components/TodoArtifactList';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const onReadFile = jest.fn<Promise<Blob>, [string, 'inline' | 'attachment']>();

function fileArtifact(fileName: string, fileType: string): Extract<TodoArtifact, { kind: 'file' }> {
  return {
    artifactId: `artifact-${fileName}`,
    todoId: 'todo-1',
    executionId: 'execution-1',
    artifactName: fileName,
    kind: 'file',
    content: { fileName, fileType, size: 2048, isFinalArtifact: true },
    createdAt: '2026-11-16T01:00:00Z',
  };
}

function versionedFileArtifact(
  fileName: string,
  fileType: string,
  contentVersion: string,
  artifactName = fileName,
): Extract<TodoArtifact, { kind: 'file' }> {
  return { ...fileArtifact(fileName, fileType), artifactName, contentVersion };
}

beforeEach(() => {
  onReadFile.mockReset();
});

test('不支持浏览器预览的产物文件禁用预览且保留下载', async () => {
  render(
    <TodoArtifactList
      artifacts={[fileArtifact('定价与功能矩阵.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')]}
      onReadFile={onReadFile}
    />,
  );

  const preview = screen.getByRole('button', { name: '预览' });
  expect(preview).toBeDisabled();
  expect(screen.getByText('该格式暂不支持在线预览')).toBeInTheDocument();
  expect(screen.getByText('该格式暂不支持在线预览')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '下载' })).toBeEnabled();

  fireEvent.click(preview);
  expect(onReadFile).not.toHaveBeenCalled();
});

test('Markdown 文件产物在页面内渲染预览，不再另开下载', async () => {
  const createObjectURL = jest.fn(() => 'blob:todo-artifact-preview');
  const revokeObjectURL = jest.fn();
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL });
  const anchorClick = jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined);
  onReadFile.mockResolvedValue(
    new Blob(['# 定价与功能矩阵\n\n- 产品 A：免费\n'], { type: 'text/markdown' }),
  );

  render(
    <TodoArtifactList
      artifacts={[fileArtifact('定价与功能矩阵.md', 'application/octet-stream')]}
      onReadFile={onReadFile}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: '预览' }));

  await waitFor(() => expect(onReadFile).toHaveBeenCalledWith('artifact-定价与功能矩阵.md', 'inline'));
  expect(await screen.findByRole('heading', { name: '定价与功能矩阵' })).toBeInTheDocument();
  expect(screen.getByText('文本')).toBeInTheDocument();
  expect(screen.getByText('产品 A：免费')).toBeInTheDocument();
  expect(screen.queryByText('该格式暂不支持在线预览')).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: /关闭文件预览/ }));
  anchorClick.mockRestore();
  expect(anchorClick).not.toHaveBeenCalled();
});

test('轮询刷新替换产物列表时保持已打开的预览,失效后在窗口内提示', async () => {
  onReadFile.mockResolvedValue(new Blob(['# 阶段报告\n\n第一版内容'], { type: 'text/markdown' }));

  const view = render(
    <TodoArtifactList
      artifacts={[versionedFileArtifact('阶段报告.md', 'text/markdown', 'v1')]}
      onReadFile={onReadFile}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByRole('heading', { name: '阶段报告' })).toBeInTheDocument();
  expect(screen.getByText('第一版内容')).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  // 轮询返回全新对象但内容版本不变:不重新读取,预览保持打开。
  view.rerender(
    <TodoArtifactList
      artifacts={[versionedFileArtifact('阶段报告.md', 'text/markdown', 'v1')]}
      onReadFile={onReadFile}
    />,
  );
  expect(screen.getByRole('heading', { name: '阶段报告' })).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  // 刷新中的瞬时空列表不能关闭预览。
  view.rerender(<TodoArtifactList artifacts={[]} loading onReadFile={onReadFile} />);
  expect(screen.getByRole('heading', { name: '阶段报告' })).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  // 刷新完成且产物已不存在:保留最后内容,并在窗口内明确提示。
  view.rerender(<TodoArtifactList artifacts={[]} onReadFile={onReadFile} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('该产物已被删除或暂时无法访问');
  expect(screen.getByRole('heading', { name: '阶段报告' })).toBeInTheDocument();
});

test('产物内容版本变化时提示主动刷新,不自动打断当前阅读', async () => {
  onReadFile
    .mockResolvedValueOnce(new Blob(['第一版内容'], { type: 'application/octet-stream' }))
    .mockResolvedValueOnce(new Blob(['第二版内容'], { type: 'application/octet-stream' }));

  const view = render(
    <TodoArtifactList
      artifacts={[versionedFileArtifact('报告.txt', 'text/plain', 'v1', '报告')]}
      onReadFile={onReadFile}
    />,
  );

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByText('第一版内容')).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  view.rerender(
    <TodoArtifactList
      artifacts={[versionedFileArtifact('报告-v2.txt', 'text/markdown', 'v2', '报告')]}
      onReadFile={onReadFile}
    />,
  );
  expect(await screen.findByRole('status')).toHaveTextContent('检测到产物内容已更新');
  expect(screen.getByText('第一版内容')).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole('button', { name: '刷新预览' }));
  expect(await screen.findByText('第二版内容')).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});

test('产物失效后读取失败仍保留窗口内提示与重试入口', async () => {
  onReadFile
    .mockResolvedValueOnce(new Blob(['可读内容'], { type: 'application/octet-stream' }))
    .mockRejectedValueOnce(new Error('产物文件不存在或已被删除。'));

  const view = render(
    <TodoArtifactList artifacts={[versionedFileArtifact('报告.txt', 'text/plain', 'v1')]} onReadFile={onReadFile} />,
  );

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByText('可读内容')).toBeInTheDocument();

  view.rerender(<TodoArtifactList artifacts={[]} onReadFile={onReadFile} />);
  expect(await screen.findByText('该产物已被删除或暂时无法访问，以下为上次加载的内容。')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  await waitFor(() => expect(onReadFile).toHaveBeenCalledTimes(2));
  expect(screen.getByText('该产物已被删除或暂时无法访问，以下为上次加载的内容。')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
});

test('图片预览在轮询替换产物对象时不会重建 object URL', async () => {
  const createObjectURL = jest.fn(() => 'blob:todo-image-preview');
  const revokeObjectURL = jest.fn();
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL });
  onReadFile.mockResolvedValue(new Blob(['image-bytes'], { type: 'image/png' }));

  const view = render(
    <TodoArtifactList artifacts={[versionedFileArtifact('架构图.png', 'image/png', 'v1')]} onReadFile={onReadFile} />,
  );

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByRole('img', { name: '架构图.png' })).toBeInTheDocument();
  expect(createObjectURL).toHaveBeenCalledTimes(1);

  view.rerender(
    <TodoArtifactList artifacts={[versionedFileArtifact('架构图.png', 'image/png', 'v1')]} onReadFile={onReadFile} />,
  );
  expect(screen.getByRole('img', { name: '架构图.png' })).toBeInTheDocument();
  expect(createObjectURL).toHaveBeenCalledTimes(1);
});

test('普通读取失败时在窗口内提供重试入口', async () => {
  onReadFile
    .mockRejectedValueOnce(new Error('网络错误'))
    .mockResolvedValueOnce(new Blob(['恢复内容'], { type: 'application/octet-stream' }));

  render(
    <TodoArtifactList artifacts={[versionedFileArtifact('报告.txt', 'text/plain', 'v1')]} onReadFile={onReadFile} />,
  );

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('预览加载失败，请重试或下载后查看。');

  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  expect(await screen.findByText('恢复内容')).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(2);
});
