/** @jest-environment jsdom */
import { SafeHtml, sanitizeMarkdownHtml, sanitizeRichHtml } from '@/components/Common/RichContent';
import { describe, expect, it } from '@jest/globals';
import '@testing-library/jest-dom/jest-globals';
import { render, screen } from '@testing-library/react';

describe('SafeHtml', () => {
  it('renders permitted formatting while excluding executable elements and attributes', () => {
    const { container } = render(
      <SafeHtml
        html={
          '<h2>发布说明</h2><img src="https://example.com/a.png" onerror="alert(1)"><script>alert(2)</script><a href="javascript:alert(3)">危险链接</a>'
        }
      />,
    );

    expect(screen.getByRole('heading', { name: '发布说明' })).toBeInTheDocument();
    expect(container.querySelector('img')).toHaveAttribute('src', 'https://example.com/a.png');
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img[onerror]')).toBeNull();
    expect(container.querySelector('a')).not.toHaveAttribute('href');
  });

  it('retains only safe href and image protocols', () => {
    const { container } = render(
      <SafeHtml
        html={
          '<a href="/docs">文档</a><a href="data:text/html,boom">不安全</a><img src="data:image/svg+xml,boom" alt="x">'
        }
      />,
    );

    expect(screen.getByRole('link', { name: '文档' })).toHaveAttribute('href', '/docs');
    expect(screen.getByText('不安全').closest('a')).not.toHaveAttribute('href');
    expect(container.querySelector('img')).not.toHaveAttribute('src');
  });
});

describe('SafeHtml richText 模式', () => {
  it('renders whitelisted color and font-size inline styles', () => {
    const { container } = render(
      <SafeHtml richText html={'<p><span style="color:#FF0000;font-size:20px">请重启 bot</span></p>'} />,
    );

    const span = container.querySelector('span');
    expect(span).not.toBeNull();
    expect(span?.style.color).toBe('rgb(255, 0, 0)');
    expect(span?.style.fontSize).toBe('20px');
  });

  it('drops style properties and values outside the whitelist', () => {
    const { container } = render(
      <SafeHtml
        richText
        html={
          '<p style="color:red;background:url(javascript:alert(1));font-size:expression(alert(2));margin-left:99px">x</p>'
        }
      />,
    );

    const p = container.querySelector('p');
    expect(p?.style.color).toBeTruthy();
    expect(p?.style.background).toBe('');
    expect(p?.style.fontSize).toBe('');
    expect(p?.style.marginLeft).toBe('');
    expect(container.innerHTML).not.toContain('javascript:');
    expect(container.innerHTML).not.toContain('expression');
  });

  it('drops invalid color and font-size values while keeping valid ones in the same attribute', () => {
    const { container } = render(
      <SafeHtml richText html={'<p style="color:red !important;font-size:20px;position:fixed">x</p>'} />,
    );

    const p = container.querySelector('p');
    expect(p?.style.color).toBe('');
    expect(p?.style.fontSize).toBe('20px');
    expect(p?.style.position).toBe('');
  });

  it('opens safe links in a new tab only when richText is enabled', () => {
    const { container, rerender } = render(<SafeHtml html={'<a href="https://example.com/doc">文档</a>'} />);

    expect(container.querySelector('a')).not.toHaveAttribute('target');

    rerender(<SafeHtml richText html={'<a href="https://example.com/doc">文档</a>'} />);
    expect(container.querySelector('a')).toHaveAttribute('target', '_blank');
    expect(container.querySelector('a')).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('opens safe links in a new tab when openLinksInNewTab is set without richText styles', () => {
    const { container } = render(
      <SafeHtml
        openLinksInNewTab
        html={'<p><a href="https://example.com/doc">文档</a></p><p style="color:red">x</p>'}
      />,
    );

    const link = container.querySelector('a');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(container.querySelector('p[style]')).toBeNull();
  });

  it('renders allowlisted highlight classes and table alignment without leaking other attributes', () => {
    const { container } = render(
      <SafeHtml
        html={
          '<pre><code class="language-js"><span class="hljs-keyword evil" onclick="alert(1)">const</span></code></pre>' +
          '<table><tr><th style="text-align:center;color:red">A</th></tr></table>'
        }
      />,
    );

    const token = container.querySelector('span');
    expect(token).toHaveClass('hljs-keyword');
    expect(token).not.toHaveClass('evil');
    expect(token).not.toHaveAttribute('onclick');
    expect(container.querySelector('code')).toHaveClass('language-js');
    const th = container.querySelector('th') as HTMLTableCellElement;
    expect(th.style.textAlign).toBe('center');
    expect(th.style.color).toBe('');
  });

  it('prunes whitespace-only headings in richText mode', () => {
    const { container } = render(
      <SafeHtml richText html={'<h2>&nbsp;</h2><h2><span>【20260101】</span></h2>'} />,
    );

    const headings = container.querySelectorAll('h2');
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent('【20260101】');
  });

  it('keeps default mode unchanged: style ignored and empty heading kept', () => {
    const { container } = render(<SafeHtml html={'<p style="color:#FF0000">x</p><h2>&nbsp;</h2>'} />);

    expect(container.querySelector('p')).not.toHaveAttribute('style');
    expect(container.querySelectorAll('h2')).toHaveLength(1);
  });
});

describe('host-owned sanitizers', () => {

  it.each([sanitizeMarkdownHtml, sanitizeRichHtml])('removes executable HTML without depending on task assets', (sanitize) => {
    const html = sanitize('<p onclick="alert(1)">safe</p><script>alert(2)</script><a href="javascript:alert(3)">link</a><iframe src="/x"></iframe>');
    const root = document.createElement('div');
    root.innerHTML = html;
    expect(root.querySelector('p')?.textContent).toBe('safe');
    expect(root.querySelector('[onclick], script, iframe')).toBeNull();
    expect(root.querySelector('a')?.hasAttribute('href')).toBe(false);
  });

  it('keeps only allowlisted highlight classes in markdown mode and rich attributes in rich mode', () => {
    const html = '<span class="hljs-keyword md" style="color:red" data-secret="x">text</span>';
    expect(sanitizeMarkdownHtml(html)).toBe('<span class="hljs-keyword">text</span>');
    expect(sanitizeRichHtml(html)).toBe('<span style="color:red">text</span>');
  });

  it('keeps highlight token classes and table alignment while stripping other classes, styles and attributes', () => {
    const html = [
      '<pre><code class="language-js extra">',
      '<span class="hljs-keyword evil" onclick="alert(1)" style="color:red">const</span>',
      '</code></pre>',
      '<table><thead><tr><th style="text-align:center">A</th></tr></thead>',
      '<tbody><tr><td style="color:red" onmouseover="alert(2)">B</td></tr></tbody></table>',
    ].join('');
    const root = document.createElement('div');
    root.innerHTML = sanitizeMarkdownHtml(html);

    expect(root.querySelector('code')?.getAttribute('class')).toBe('language-js');
    const token = root.querySelector('span');
    expect(token?.getAttribute('class')).toBe('hljs-keyword');
    expect(token?.hasAttribute('onclick')).toBe(false);
    expect(token?.hasAttribute('style')).toBe(false);
    expect(root.querySelector('th')?.getAttribute('style')).toBe('text-align:center');
    expect(root.querySelector('td')?.hasAttribute('style')).toBe(false);
    expect(root.querySelector('td')?.hasAttribute('onmouseover')).toBe(false);
  });
});
