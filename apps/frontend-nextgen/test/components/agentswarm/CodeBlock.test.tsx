/** @jest-environment jsdom */
/**
 * The run detail page's code blocks.
 *
 * A payload is data: it must be shown exactly as stored, with whitespace intact,
 * and nothing else layered on top of it.
 */
import '@testing-library/jest-dom';
import { render } from '@testing-library/react';
import { CodeBlock } from '@/components/agentswarm/CodeBlock';

describe('CodeBlock', () => {
  test('原样呈现文本，保留换行与缩进', () => {
    const value = 'line 1\n  indented\n\tTabbed';
    const { container } = render(<CodeBlock value={value} />);

    const pre = container.querySelector('pre');
    expect(pre).toBeInTheDocument();
    expect(pre?.className).toContain('whitespace-pre');
    expect(pre?.textContent).toBe(value);
  });

  test('不叠加复制按钮等浮层', () => {
    const { container } = render(<CodeBlock value="hello" />);
    // 块就是纯文本：没有按钮、没有绝对定位覆盖层
    expect(container.querySelector('button')).toBeNull();
    expect(container.querySelector('[class*="absolute"]')).toBeNull();
  });

  test('高度受限：大载荷在块内滚动', () => {
    const { container } = render(<CodeBlock value={'y'.repeat(3000)} maxHeight="12rem" />);
    const pre = container.querySelector('pre') as HTMLElement;
    expect(pre.style.maxHeight).toBe('12rem');
    expect(pre.className).toContain('overflow-auto');
  });

  test('宽度被块约束，不撑开卡片', () => {
    const { container } = render(<CodeBlock value={'x'.repeat(500)} />);
    const pre = container.querySelector('pre') as HTMLElement;
    expect(pre.className).toContain('min-w-0');
    expect(pre.className).toContain('w-full');
  });
});