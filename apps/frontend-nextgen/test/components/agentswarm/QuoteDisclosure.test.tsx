/** @jest-environment jsdom */
/**
 * The collapsed 指令/输出 row on the Agent Compute run detail page.
 *
 * A long instruction used to grow the trigger past the card and push the
 * chevron out of place, which is what made the row read as a mangled line. The
 * row is now a fixed single line whose preview truncates, so these tests assert
 * the classes that establish that shrink chain — jsdom does no layout, so the
 * class contract is the observable thing here.
 */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { QuoteDisclosure } from '@/components/agentswarm/QuoteDisclosure';

/**
 * The disclosure trigger for a label.
 *
 * Matched on a prefix rather than a regex substring: once a block is expanded it
 * also carries a "复制输出" action, which a loose `/输出/` would match too.
 */
function trigger(label: string): HTMLElement {
  const found = screen
    .getAllByRole('button')
    .find((button) => button.textContent?.trim().startsWith(label));
  if (!found) throw new Error(`no disclosure trigger for ${label}`);
  return found;
}

function previewOf(label: string): HTMLElement | null {
  // The preview is the trigger's last span, present only while collapsed.
  const spans = trigger(label).querySelectorAll('span');
  return (spans[spans.length - 1] as HTMLElement | null) ?? null;
}

describe('QuoteDisclosure 折叠态', () => {
  test('超长指令：触发器单行且预览可截断，箭头与标签不收缩', () => {
    const long = 'x'.repeat(2000);
    render(<QuoteDisclosure label="指令" value={long} preview={long} tone="muted" />);

    const button = trigger('指令');
    // 触发器被宽度约束：w-full 限制在父容器内，min-w-0 允许收缩，不再 flex-wrap
    expect(button).toHaveClass('w-full');
    expect(button).toHaveClass('min-w-0');
    expect(button).toHaveClass('max-w-full');
    expect(button).not.toHaveClass('flex-wrap');
    expect(button).not.toHaveClass('self-start');

    // 图标与标签保持原宽，不会被预览挤走
    const icon = button.querySelector('svg');
    expect(icon).toHaveClass('shrink-0');
    expect(button.querySelectorAll('span')[0]).toHaveClass('shrink-0');

    // 预览占剩余宽度并可省略
    const preview = previewOf('指令');
    expect(preview).toHaveClass('min-w-0');
    expect(preview).toHaveClass('flex-1');
    expect(preview).toHaveClass('truncate');
    expect(preview).toHaveTextContent(long);
  });

  test('超长输出：与指令共用同一套截断契约', () => {
    const long = 'y'.repeat(2000);
    render(<QuoteDisclosure label="输出" value={long} preview={long} />);

    expect(trigger('输出')).toHaveClass('w-full', 'min-w-0', 'max-w-full');
    expect(previewOf('输出')).toHaveClass('min-w-0', 'flex-1', 'truncate');
  });

  test('短预览：原样显示，不加省略', () => {
    render(<QuoteDisclosure label="指令" value="产出 hello" preview="产出 hello" />);

    const preview = previewOf('指令');
    // 截断 class 是无条件的；短文本不会真的被省略，文本仍是完整的
    expect(preview).toHaveTextContent('产出 hello');
    expect(preview).not.toHaveClass('line-clamp-1');
    expect(preview?.textContent).toBe('产出 hello');
  });

  test('未提供预览时只显示标签', () => {
    render(<QuoteDisclosure label="输出" value="" />);

    const button = trigger('输出');
    expect(button.querySelectorAll('span')).toHaveLength(1);
  });

  test('展开时不再渲染预览', () => {
    render(<QuoteDisclosure label="指令" value="some text" preview="some text" />);
    fireEvent.click(trigger('指令'));
    // 展开后只剩图标与标签，预览 span 消失
    expect(trigger('指令').querySelectorAll('span')).toHaveLength(1);
  });
});

describe('QuoteDisclosure 展开态', () => {
  test('结构化输出以代码块原样渲染，宽度被块约束', () => {
    const token = 'z'.repeat(500);
    const json = JSON.stringify({ text: token, steps: [1, 2] }, null, 2);
    render(<QuoteDisclosure label="输出" value={json} preview={token} />);

    fireEvent.click(trigger('输出'));
    const pre = trigger('输出').parentElement?.querySelector('pre');
    expect(pre).not.toBeNull();

    // 原样保留缩进
    expect(pre).toHaveClass('whitespace-pre');
    expect(pre?.textContent).toBe(json);
    // 内容宽度被块限制：块自身滚动，不撑宽卡片
    expect(pre).toHaveClass('overflow-auto');
    // 高度仍受限，大载荷不挤走日志其余部分
    expect(pre?.style.maxHeight).toBe('16rem');
  });

  test('展开的输出是纯代码块，不带复制等浮层', () => {
    const json = JSON.stringify({ text: 'line1\nline2' }, null, 2);
    render(<QuoteDisclosure label="输出" value={json} preview="…" />);

    fireEvent.click(trigger('输出'));
    const pre = trigger('输出').parentElement?.querySelector('pre');
    expect(pre?.textContent).toBe(json);
    // 块自身不带按钮浮层（触发按钮是它的兄弟节点）
    expect(pre?.querySelector('button')).toBeNull();
    expect(pre?.querySelector('[class*="absolute"]')).toBeNull();
    // 不再走 Markdown 渲染路径
    expect(trigger('输出').parentElement?.querySelector('.markdown-body')).toBeNull();
  });

  test('展开的输出保留引用竖线，与指令块观感一致', () => {
    render(<QuoteDisclosure label="输出" value="{}" preview="…" />);
    fireEvent.click(trigger('输出'));

    // 指令块的竖线来自 .markdown-body blockquote；输出块走 pre，必须自带同样的左边框
    const wrapper = trigger('输出').parentElement?.querySelector('pre')?.closest('div[class*="border-l"]');
    expect(wrapper).not.toBeNull();
    expect(wrapper?.className).toContain('border-l-[3px]');
    expect(wrapper?.className).toContain('border-border');
  });

  test('指令也以代码块呈现，标记不被当作格式', () => {
    // 指令是取走用的数据：加粗标记应保留为字面量，而不是渲染成 <strong>
    const value = '**重要**：按步骤执行\n第二行';
    render(<QuoteDisclosure label="指令" value={value} preview="指令预览" tone="muted" />);

    fireEvent.click(trigger('指令'));
    const pre = trigger('指令').parentElement?.querySelector('pre');
    expect(pre).toBeInTheDocument();
    expect(pre?.textContent).toBe(value);
    expect(pre?.querySelector('strong')).toBeNull();
    // 不再走 Markdown 渲染路径
    expect(trigger('指令').parentElement?.querySelector('.markdown-body')).toBeNull();
    // 与输出一致：纯代码块，无浮层
    expect(pre?.querySelector('button')).toBeNull();
    expect(pre?.querySelector('[class*="absolute"]')).toBeNull();
  });

  test('展开/收起可逆，收起后预览恢复', () => {
    render(<QuoteDisclosure label="指令" value="hello world" preview="hello world" />);

    const button = trigger('指令');
    expect(button).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(button);
    expect(trigger('指令')).toHaveAttribute('aria-expanded', 'true');
    expect(trigger('指令').parentElement?.querySelector('pre')).toBeInTheDocument();
    expect(screen.getByText(/hello world/)).toBeInTheDocument();

    fireEvent.click(trigger('指令'));
    expect(trigger('指令')).toHaveAttribute('aria-expanded', 'false');
    expect(trigger('指令').parentElement?.querySelector('pre')).toBeNull();
    expect(previewOf('指令')).toHaveClass('truncate');
  });
});