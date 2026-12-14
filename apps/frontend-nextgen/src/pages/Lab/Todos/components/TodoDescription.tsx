import { highlightCode, SafeHtml, sanitizeMarkdownHtml } from '@/components/Common/RichContent';
import MarkdownIt from 'markdown-it';
import { useMemo } from 'react';

const markdown = new MarkdownIt({
  html: false,
  breaks: true,
  linkify: true,
  highlight: highlightCode,
});

/** 将后端标准化后的安全 Markdown 渲染为待办描述，不直接执行来源 HTML。 */
export function TodoDescription({ content, clamped }: { content: string; clamped: boolean }) {
  const html = useMemo(
    () => sanitizeMarkdownHtml(markdown.render(content)),
    [content],
  );

  if (!content) {
    return <p className="m-0 text-sm leading-relaxed text-foreground">暂无描述</p>;
  }

  return (
    <SafeHtml
      html={html}
      className={[
        // markdown-body 提供表格、代码块、引用块、图片与分隔线等 GFM 块级样式；
        // 下方 utilities 只补充待办详情特有的标题层级与间距。
        'todo-description markdown-body max-w-none break-words text-sm leading-relaxed text-foreground',
        '[&>h1]:mt-4 [&>h1]:mb-2 [&>h1]:text-xl [&>h1]:font-semibold [&>h1]:first:mt-0',
        '[&>h2]:mt-4 [&>h2]:mb-2 [&>h2]:text-lg [&>h2]:font-semibold [&>h2]:first:mt-0',
        '[&>h3]:mt-4 [&>h3]:mb-2 [&>h3]:text-base [&>h3]:font-semibold [&>h3]:first:mt-0',
        '[&>h4]:mt-4 [&>h4]:mb-2 [&>h4]:text-[15px] [&>h4]:font-semibold [&>h4]:first:mt-0',
        '[&>h5]:mt-4 [&>h5]:mb-2 [&>h5]:text-sm [&>h5]:font-semibold [&>h5]:first:mt-0',
        '[&>h6]:mt-3 [&>h6]:mb-2 [&>h6]:text-sm [&>h6]:font-semibold [&>h6]:first:mt-0',
        '[&>p]:my-2',
        '[&_ul]:my-2 [&_ul]:list-disc [&_ul]:pl-5',
        '[&_ol]:my-2 [&_ol]:list-decimal [&_ol]:pl-5',
        '[&_li]:my-0.5',
        '[&>a]:text-primary [&>a]:no-underline [&>a:hover]:underline',
        clamped ? 'line-clamp-6' : '',
      ].join(' ')}
      openLinksInNewTab
    />
  );
}
