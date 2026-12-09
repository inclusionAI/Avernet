/** @jest-environment jsdom */
import type { TodoArtifact, TodoProgressStep, TodoStageProgress } from '@/domain/todos/models';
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

test('执行中轮询替换同一产物对象时不重复加载已打开的预览', async () => {
  onReadFile.mockResolvedValue(
    new Blob(['# 执行中产物\n'], { type: 'text/markdown' }),
  );
  const artifact = fileArtifact('执行中产物.md', 'text/markdown');
  const view = render(
    <TodoArtifactList artifacts={[artifact]} onReadFile={onReadFile} />,
  );

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByRole('heading', { name: '执行中产物' })).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  view.rerender(
    <TodoArtifactList
      artifacts={[{ ...artifact, content: { ...artifact.content } }]}
      onReadFile={onReadFile}
    />,
  );

  await waitFor(() => expect(onReadFile).toHaveBeenCalledTimes(1));
  expect(screen.getByRole('heading', { name: '执行中产物' })).toBeInTheDocument();
});

test('轮询清空产物列表或加载失败时保留预览窗口并提示产物不可用', async () => {
  onReadFile.mockResolvedValue(new Blob(['# 观察中的产物\n'], { type: 'text/markdown' }));
  const artifact = fileArtifact('观察中的产物.md', 'text/markdown');
  const view = render(<TodoArtifactList artifacts={[artifact]} onReadFile={onReadFile} />);

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByRole('heading', { name: '观察中的产物' })).toBeInTheDocument();

  view.rerender(<TodoArtifactList artifacts={[]} loading onReadFile={onReadFile} />);

  expect(screen.getByRole('button', { name: /关闭文件预览/ })).toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('产物暂不可用');
  expect(screen.getByRole('heading', { name: '观察中的产物' })).toBeInTheDocument();

  view.rerender(
    <TodoArtifactList artifacts={[]} error="产物加载失败" onReadFile={onReadFile} />,
  );

  expect(screen.getByRole('button', { name: /关闭文件预览/ })).toBeInTheDocument();
  expect(screen.getByRole('alert')).toHaveTextContent('产物暂不可用');

  view.rerender(<TodoArtifactList artifacts={[artifact]} onReadFile={onReadFile} />);

  expect(screen.queryByText(/产物暂不可用/)).not.toBeInTheDocument();
  expect(screen.getByRole('heading', { name: '观察中的产物' })).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);
});

test('后端 availability 标记删除时在预览窗口内给出明确提示', async () => {
  onReadFile.mockResolvedValue(new Blob(['# 已删除产物\n'], { type: 'text/markdown' }));
  const artifact = fileArtifact('已删除产物.md', 'text/markdown');
  const view = render(<TodoArtifactList artifacts={[artifact]} onReadFile={onReadFile} />);

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByRole('heading', { name: '已删除产物' })).toBeInTheDocument();

  view.rerender(
    <TodoArtifactList artifacts={[{ ...artifact, availability: 'deleted' }]} onReadFile={onReadFile} />,
  );

  expect(screen.getByRole('alert')).toHaveTextContent('该产物已被删除');
  expect(screen.getByRole('button', { name: /关闭文件预览/ })).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);
});

test('轮询带回新版本时提示主动刷新，不自动重载打断阅读', async () => {
  onReadFile
    .mockResolvedValueOnce(new Blob(['# 旧内容\n'], { type: 'text/markdown' }))
    .mockResolvedValueOnce(new Blob(['# 新内容\n'], { type: 'text/markdown' }));
  const artifact = fileArtifact('版本产物.md', 'text/markdown');
  const view = render(<TodoArtifactList artifacts={[artifact]} onReadFile={onReadFile} />);

  fireEvent.click(screen.getByRole('button', { name: '预览' }));
  expect(await screen.findByRole('heading', { name: '旧内容' })).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  view.rerender(
    <TodoArtifactList
      artifacts={[{ ...artifact, content: { ...artifact.content, size: 4096 } }]}
      onReadFile={onReadFile}
    />,
  );

  expect(await screen.findByText(/产物内容已更新/)).toBeInTheDocument();
  expect(screen.getByRole('heading', { name: '旧内容' })).toBeInTheDocument();
  expect(onReadFile).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole('button', { name: '刷新内容' }));

  await waitFor(() => expect(onReadFile).toHaveBeenCalledTimes(2));
  expect(await screen.findByRole('heading', { name: '新内容' })).toBeInTheDocument();
  expect(screen.queryByText(/产物内容已更新/)).not.toBeInTheDocument();
});

interface StageOptions {
  code: string;
  name: string;
  order: number;
  stageInstanceId: string;
  stageRolloutId?: number;
}

function stageProgress(options: StageOptions): TodoStageProgress {
  const step: TodoProgressStep = {
    stepId: `${options.code}-step`,
    name: options.name,
    detail: '执行完成',
  };
  return {
    stageInstanceId: options.stageInstanceId,
    code: options.code,
    name: options.name,
    order: options.order,
    kind: 'stage',
    status: 'completed',
    ownerUserId: 'user-1',
    ownerUserName: '风太',
    executorSubjectId: 'bot-1',
    executorSubjectName: 'Bot',
    summary: '',
    steps: [step],
    outputs: [],
    attemptCount: 1,
    detailsLoaded: true,
    ignoredMessageCount: 0,
    stageRolloutId: options.stageRolloutId,
    reviewRequired: false,
  };
}

test('产物按阶段分组，并且每个阶段可以独立收起', () => {
  const analysisArtifact = {
    ...fileArtifact('需求分析.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
    artifactId: 'artifact-analysis',
    artifactName: '需求分析报告',
    executionId: 'product_stage_1001',
  };
  const designArtifact = {
    artifactId: 'artifact-design',
    todoId: 'todo-1',
    executionId: 'product_stage_2002',
    artifactName: '交互设计说明',
    kind: 'text' as const,
    content: { text: '设计产物内容', isFinalArtifact: true },
    createdAt: '2026-12-07T01:00:00Z',
  };

  render(
    <TodoArtifactList
      artifacts={[analysisArtifact, designArtifact]}
      stages={[
        stageProgress({
          code: 'design',
          name: '交互设计',
          order: 2,
          stageInstanceId: 'stage-design',
          stageRolloutId: 2002,
        }),
        stageProgress({
          code: 'analysis',
          name: '需求分析',
          order: 1,
          stageInstanceId: 'stage-analysis',
          stageRolloutId: 1001,
        }),
      ]}
      onReadFile={onReadFile}
    />,
  );

  expect(screen.getByText('需求分析报告')).toBeInTheDocument();
  expect(screen.getByText('交互设计说明')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '收起需求分析' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '收起交互设计' })).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '收起需求分析' }));
  expect(screen.queryByText('需求分析报告')).not.toBeInTheDocument();
  expect(screen.getByText('交互设计说明')).toBeInTheDocument();
});

test('产物按 stage_code 分组，优先于临时 execution_id 反推', () => {
  const analysisArtifact = {
    ...fileArtifact('需求分析.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
    artifactId: 'artifact-analysis-code',
    artifactName: '需求分析报告',
    executionId: 'legacy-execution-id',
    stageCode: 'analysis',
  };
  const designArtifact = {
    ...fileArtifact('交互设计说明.pdf', 'application/pdf'),
    artifactId: 'artifact-design-code',
    artifactName: '交互设计说明',
    executionId: 'legacy-execution-id',
    stageCode: 'design',
  };

  render(
    <TodoArtifactList
      artifacts={[analysisArtifact, designArtifact]}
      stages={[
        stageProgress({
          code: 'analysis',
          name: '需求分析',
          order: 1,
          stageInstanceId: 'stage-analysis',
          stageRolloutId: 3001,
        }),
        stageProgress({
          code: 'design',
          name: '交互设计',
          order: 2,
          stageInstanceId: 'stage-design',
          stageRolloutId: 3002,
        }),
      ]}
      onReadFile={onReadFile}
    />,
  );

  expect(screen.getByRole('button', { name: '收起需求分析' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '收起交互设计' })).toBeInTheDocument();
  expect(screen.queryByText('执行产物')).not.toBeInTheDocument();

});
test('stage_code 分组不依赖 stage_rollout_id', () => {
  const analysisArtifact = {
    ...fileArtifact('需求分析.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'),
    artifactId: 'artifact-analysis-without-rollout',
    artifactName: '需求分析报告',
    executionId: 'product_stage_1001',
    stageCode: 'analysis',
  };
  const designArtifact = {
    artifactId: 'artifact-design-without-rollout',
    todoId: 'todo-1',
    executionId: 'product_stage_2002',
    artifactName: '交互设计说明',
    kind: 'text' as const,
    content: { text: '设计产物内容', isFinalArtifact: true },
    createdAt: '2026-12-08T01:00:00Z',
    stageCode: 'design',
  };

  render(
    <TodoArtifactList
      artifacts={[analysisArtifact, designArtifact]}
      stages={[
        stageProgress({
          code: 'analysis',
          name: '需求分析',
          order: 1,
          stageInstanceId: 'stage-analysis',
        }),
        stageProgress({
          code: 'design',
          name: '交互设计',
          order: 2,
          stageInstanceId: 'stage-design',
        }),
      ]}
      onReadFile={onReadFile}
    />,
  );

  expect(screen.getByRole('button', { name: '收起需求分析' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '收起交互设计' })).toBeInTheDocument();
  expect(screen.queryByText('执行产物')).not.toBeInTheDocument();
});
