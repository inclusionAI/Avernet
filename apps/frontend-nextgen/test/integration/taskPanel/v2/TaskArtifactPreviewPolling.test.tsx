/** @jest-environment jsdom */
// 待办轮询与产物预览解耦：轮询重建产物对象/内容更新/产物消失时，预览窗口保持打开，
// 只有用户主动关闭才结束；内容更新只给非阻断刷新提示，不自动重置阅读内容。
import { describe, expect, it } from '@jest/globals';
import type { TaskArtifactView } from '@task-panel-test/panel/types';
import { ArtifactsSection } from '@task-panel-test/panel/v2/ArtifactsSection';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen } from '@testing-library/react';

const context = { taskId: 'task-1', ownerBotId: 'bot-1', ownerUserId: 'user-1' };

function textArtifact(overrides: Partial<TaskArtifactView> = {}): TaskArtifactView {
  return {
    id: 'artifact-text',
    name: '阶段结论.txt',
    type: 'document',
    kind: 'text',
    summary: '第一版结论',
    updatedAt: '2026-12-04T00:00:00.000Z',
    fileRef: null,
    nodeId: null,
    ...overrides,
  };
}

describe('产物预览与待办轮询解耦', () => {
  it('轮询重建同内容产物对象不关闭/不重置预览；内容更新只提示主动刷新', () => {
    const first = textArtifact();
    const { rerender } = render(<ArtifactsSection artifacts={[first]} apiBaseUrl="" context={context} />);

    fireEvent.click(screen.getByRole('button', { name: '预览产物 阶段结论.txt' }));
    const previewText = screen.getByTestId('task-artifact-plain-text');
    expect(previewText).toHaveTextContent('第一版结论');
    previewText.scrollTop = 120;

    // 模拟轮询：列表重建为新的对象引用，但内容未变化。
    rerender(<ArtifactsSection artifacts={[{ ...first }]} apiBaseUrl="" context={context} />);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByTestId('task-artifact-plain-text')).toHaveTextContent('第一版结论');
    expect(screen.getByTestId('task-artifact-plain-text').scrollTop).toBe(120);
    expect(screen.queryByTestId('task-artifact-preview-update')).toBeNull();

    // 模拟轮询：同一产物内容更新。窗口和旧内容保持，仅展示非阻断提示。
    const updated = textArtifact({ summary: '第二版结论', updatedAt: '2026-12-04T00:05:00.000Z' });
    rerender(<ArtifactsSection artifacts={[updated]} apiBaseUrl="" context={context} />);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByTestId('task-artifact-preview-update')).toHaveTextContent('产物内容已更新');
    expect(screen.getByTestId('task-artifact-plain-text')).toHaveTextContent('第一版结论');

    fireEvent.click(screen.getByRole('button', { name: '刷新预览' }));
    expect(screen.getByTestId('task-artifact-plain-text')).toHaveTextContent('第二版结论');
    expect(screen.queryByTestId('task-artifact-preview-update')).toBeNull();
  });

  it('产物从轮询结果消失时保持预览打开并在窗口内提示，用户关闭后才结束', () => {
    const first = textArtifact();
    const { rerender } = render(<ArtifactsSection artifacts={[first]} apiBaseUrl="" context={context} />);

    fireEvent.click(screen.getByRole('button', { name: '预览产物 阶段结论.txt' }));
    rerender(<ArtifactsSection artifacts={[]} apiBaseUrl="" context={context} />);

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByTestId('task-artifact-preview-unavailable')).toHaveTextContent('已失效、被删除或暂时无法访问');
    expect(screen.getByTestId('task-artifact-plain-text')).toHaveTextContent('第一版结论');

    fireEvent.click(screen.getByRole('button', { name: '关闭产物预览' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('列表新增其他产物不影响当前预览', () => {
    const first = textArtifact();
    const { rerender } = render(<ArtifactsSection artifacts={[first]} apiBaseUrl="" context={context} />);

    fireEvent.click(screen.getByRole('button', { name: '预览产物 阶段结论.txt' }));
    rerender(
      <ArtifactsSection
        artifacts={[first, textArtifact({ id: 'artifact-other', name: '其他产物.txt', summary: '其他内容' })]}
        apiBaseUrl=""
        context={context}
      />,
    );

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByTestId('task-artifact-plain-text')).toHaveTextContent('第一版结论');
    expect(screen.queryByTestId('task-artifact-preview-update')).toBeNull();
    expect(screen.queryByTestId('task-artifact-preview-unavailable')).toBeNull();
  });

  it.each([
    ['deleted', '该产物已被删除'],
    ['expired', '该产物已过期'],
    ['inaccessible', '该产物暂时无法访问'],
  ])('后端返回 availability=%s 时在预览内展示对应的失效提示', (availability, expected) => {
    const first = textArtifact();
    const { rerender } = render(<ArtifactsSection artifacts={[first]} apiBaseUrl="" context={context} />);

    fireEvent.click(screen.getByRole('button', { name: '预览产物 阶段结论.txt' }));
    rerender(<ArtifactsSection artifacts={[textArtifact({ availability })]} apiBaseUrl="" context={context} />);

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByTestId('task-artifact-preview-unavailable')).toHaveTextContent(expected);
  });
});
