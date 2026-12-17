/** @jest-environment jsdom */
// CodeBlock —— 对话代码块渲染器的行为测试：标题栏与复制、未标语言不高亮、
// 超长行保护、流式输出时延迟高亮、主题跟随明暗、专用语言渲染器委托、扩展注册。
import { CodeBlock, codeBlockPlugin, PlainPre } from '@/components/Workspace/CodeBlock';
import { describe, expect, it, jest } from '@jest/globals';
import { getLanguageRenderer } from '@tc-chat/ui/es/MarkdownRender/plugins';
import type { ReactNode } from 'react';
import '@testing-library/jest-dom/jest-globals';
import { act, render, screen } from '@testing-library/react';

const writeText = jest.fn<Promise<void>, [string]>(() => Promise.resolve());
Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });

// 模拟工厂内不能引用从 @jest/globals 导入的 jest（此时尚未初始化），须在工厂内获取。
jest.mock('@tc-chat/ui/es/MarkdownRender/plugins', () => ({
  getLanguageRenderer: require('@jest/globals').jest.fn(() => undefined),
}));
jest.mock('react-syntax-highlighter', () => ({
  PrismAsync: require('@jest/globals').jest.fn(({ children }: { children?: ReactNode }) => (
    <pre data-testid="highlighted">{children}</pre>
  )),
}));
jest.mock('react-syntax-highlighter/dist/esm/styles/prism', () => ({
  oneDark: { 'pre[class*="language-"]': { background: '#282c34', color: '#abb2bf' } },
  oneLight: { 'pre[class*="language-"]': { background: '#fafafa', color: '#383a42' } },
}));

describe('CodeBlock', () => {
  it('keeps inline code inline without a title bar', () => {
    render(<CodeBlock>const a = 1</CodeBlock>);
    expect(screen.getByText('const a = 1').tagName).toBe('CODE');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('highlighted')).not.toBeInTheDocument();
  });

  it('leaves an unlabelled block plain, with neither highlighting nor a title bar', () => {
    render(
      <CodeBlock block lang={undefined}>
        {'const a = 1'}
      </CodeBlock>,
    );
    expect(screen.getByText('const a = 1').tagName).toBe('PRE');
    expect(screen.queryByTestId('highlighted')).not.toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('shows the language, highlights the code and copies the full source', async () => {
    const source = 'const a = 1\nconst b = 2';
    render(
      <CodeBlock block lang="ts">
        {source}
      </CodeBlock>,
    );
    expect(screen.getByText('ts')).toBeInTheDocument();
    expect(screen.getByTestId('highlighted').textContent).toBe(source);
    // The source must not be rendered a second time as a plain copy.
    expect(screen.getAllByText(/const b = 2/)).toHaveLength(1);

    await act(async () => {
      screen.getByRole('button', { name: '复制' }).click();
    });
    expect(writeText).toHaveBeenCalledWith(source);
    expect(screen.getByRole('button', { name: '已复制' })).toBeInTheDocument();
  });

  it('skips highlighting when a line is too long', () => {
    render(
      <CodeBlock block lang="ts">
        {'x'.repeat(801)}
      </CodeBlock>,
    );
    expect(screen.queryByTestId('highlighted')).not.toBeInTheDocument();
    expect(screen.getByText('ts')).toBeInTheDocument();
  });

  it('highlights only complete lines once streaming pauses, keeping the unfinished tail plain', () => {
    jest.useFakeTimers();
    try {
      const { unmount } = render(
        <CodeBlock block lang="ts" streamStatus="loading">
          {'const a = 1\nconst b'}
        </CodeBlock>,
      );
      // Nothing has paused yet: the whole block stays plain.
      expect(screen.queryByTestId('highlighted')).not.toBeInTheDocument();

      act(() => {
        jest.advanceTimersByTime(120);
      });
      // Compare the raw text: whitespace-normalizing matchers would hide the trailing newline.
      expect(screen.getByTestId('highlighted').textContent).toBe('const a = 1\n');
      expect(screen.getByText('const b')).not.toHaveAttribute('data-testid', 'highlighted');
      unmount();
    } finally {
      jest.useRealTimers();
    }
  });

  it('follows the dark flag on the document root', () => {
    document.documentElement.classList.add('dark');
    try {
      const { container, unmount } = render(
        <CodeBlock block lang="ts">
          {'const a = 1'}
        </CodeBlock>,
      );
      const body = container.querySelector<HTMLElement>('[data-lang="ts"] > div:last-child');
      expect(body).toHaveStyle({ background: '#282c34' });
      unmount();
    } finally {
      document.documentElement.classList.remove('dark');
    }
    const { container } = render(
      <CodeBlock block lang="ts">
        {'const a = 1'}
      </CodeBlock>,
    );
    expect(container.querySelector<HTMLElement>('[data-lang="ts"] > div:last-child')).toHaveStyle({ background: '#fafafa' });
  });

  it('delegates languages with a dedicated renderer', () => {
    const Mermaid = () => <div data-testid="mermaid-stub" />;
    (getLanguageRenderer as unknown as { mockReturnValueOnce: (component: unknown) => void }).mockReturnValueOnce(Mermaid);
    render(
      <CodeBlock block lang="mermaid">
        {'graph TD; A-->B'}
      </CodeBlock>,
    );
    expect(screen.getByTestId('mermaid-stub')).toBeInTheDocument();
    expect(screen.queryByText('mermaid')).not.toBeInTheDocument();
  });

  it('registers itself over the default pre and code components', () => {
    expect(codeBlockPlugin.componentFactory?.()).toEqual({ pre: PlainPre, code: CodeBlock });
    const { container } = render(
      <PlainPre>
        <span>plain</span>
      </PlainPre>,
    );
    expect(container.querySelector('pre')).not.toBeInTheDocument();
    expect(screen.getByText('plain')).toBeInTheDocument();
  });
});
