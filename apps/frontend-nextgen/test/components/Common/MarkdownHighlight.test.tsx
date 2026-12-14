/** @jest-environment jsdom */
import { TodoDescription } from '@/pages/Lab/Todos/components/TodoDescription';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { render } from '@testing-library/react';

function renderDescription(content: string): HTMLElement {
  const { container } = render(<TodoDescription content={content} clamped={false} />);
  return container;
}

describe('TodoDescription Markdown 语法高亮', () => {
  it('为 javascript 围栏代码块生成 token 级 hljs class', () => {
    const container = renderDescription(
      ['```javascript', 'const answer = "hi"; // note', '```'].join('\n'),
    );

    const code = container.querySelector('code.language-javascript');
    expect(code).not.toBeNull();
    expect(code?.querySelector('.hljs-keyword')).toHaveTextContent('const');
    expect(code?.querySelector('.hljs-string')).toHaveTextContent('"hi"');
    expect(code?.querySelector('.hljs-comment')).toHaveTextContent('// note');
  });

  it.each([
    ['javascript', 'const value = 1;'],
    ['typescript', 'interface User { name: string }'],
    ['python', 'def greet():\n    return "hi"'],
    ['bash', 'if [ -f file ]; then echo "hi"; fi'],
    ['java', 'public class Demo {}'],
    ['go', 'func main() { println("hi") }'],
    ['rust', 'fn main() { let value = 1; }'],
    ['html', '<div class="demo">hi</div>'],
    ['css', '.demo { color: red; }'],
    ['json', '{"name": "demo"}'],
    ['yaml', 'name: demo'],
    ['sql', 'SELECT * FROM demo;'],
    ['markdown', '# Demo'],
  ])('识别语言标识 %s 并产生高亮 token', (language, source) => {
    const container = renderDescription(['```' + language, source, '```'].join('\n'));

    const code = container.querySelector(`code.language-${language}`);
    expect(code).not.toBeNull();
    expect(code?.querySelectorAll('span[class^="hljs-"]').length ?? 0).toBeGreaterThan(0);
  });

  it.each([
    ['js', 'const value = 1;'],
    ['ts', 'const value: number = 1;'],
    ['py', 'def greet():\n    return "hi"'],
    ['sh', 'echo "hi"'],
    ['yml', 'name: demo'],
    ['md', '# Demo'],
  ])('展开语言别名 %s 并产生高亮 token', (alias, source) => {
    const container = renderDescription(['```' + alias, source, '```'].join('\n'));

    const code = container.querySelector(`code.language-${alias}`);
    expect(code).not.toBeNull();
    expect(code?.querySelectorAll('span[class^="hljs-"]').length ?? 0).toBeGreaterThan(0);
  });

  it('未支持语言回退为纯文本且保留代码内容', () => {
    const container = renderDescription(
      ['```definitely-unknown', 'const value = "kept";', '```'].join('\n'),
    );

    const code = container.querySelector('code.language-definitely-unknown');
    expect(code).not.toBeNull();
    expect(code?.querySelector('span')).toBeNull();
    expect(code).toHaveTextContent('const value = "kept";');
  });

  it('无语言标识回退为纯文本且保留代码内容', () => {
    const container = renderDescription(['```', 'plain text code', '```'].join('\n'));

    const code = container.querySelector('pre code');
    expect(code).not.toBeNull();
    expect(code?.querySelector('span')).toBeNull();
    expect(code).toHaveTextContent('plain text code');
  });

  it('高亮 token 不携带事件处理器或未授权 class', () => {
    const container = renderDescription(
      ['```javascript', 'const value = "<script>alert(1)</script>";', '```'].join('\n'),
    );

    const code = container.querySelector('code.language-javascript');
    expect(code).not.toBeNull();
    expect(code?.querySelector('script')).toBeNull();
    expect(code?.querySelector('[onclick], [onerror]')).toBeNull();
    expect(code?.querySelector('.evil')).toBeNull();
  });
});
